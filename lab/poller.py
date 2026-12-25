"""Watch pull requests for lab labels by polling the REST API (no inbound webhooks).

  gate: <core>         -> gate on a <core> board
  bench: <core>        -> bench (lab/<core>-perf)
  smoke: <core>        -> smoke (lab/<core>-smoke)
  <approve_label>      -> a maintainer's go-ahead for a fork PR from an author outside allow_authors;
                          the lab removes it after queueing, so it approves one head only.
PR code never runs on the lab host: jobs fetch CI artifacts (data) and run them on the boards."""
import re
import time
import traceback
from . import db, report
from .config import CFG
from .github import GH, GitHubError

LABEL = re.compile(r"^(gate|bench|smoke):\s*(sgx\d{3})$")


def wanted(labels):
    """[(type, core)] the labels ask for."""
    out = [LABEL.match(l).groups() for l in labels if LABEL.match(l)]
    live = CFG.get("live_cores")
    return [(t, c) for t, c in out if live is None or c in live]


def trusted(pr, repo):
    a = pr["user"]["login"]
    if a in CFG["allow_authors"] or a in CFG["maintainers"]:
        return True, f"author {a}"
    if pr["head"]["repo"] and pr["head"]["repo"]["full_name"] == repo:
        return True, "branch in the repository"
    return False, f"fork author {a}"


def is_bot(actor):
    return actor.get("type") == "Bot" or (actor.get("login") or "").endswith("[bot]")


def label_approver(gh, repo, number, label):
    """Who last applied `label`, if a person with write access; else None. A label a bot applied (or
    re-applied after a person) never approves fork code."""
    actor, page = None, 1
    while page <= 5:
        ev = gh.get(f"/repos/{repo}/issues/{number}/events?per_page=100&page={page}")
        for e in ev:
            if e.get("event") == "labeled" and e.get("label", {}).get("name") == label:
                a = e.get("actor") or {}
                actor = None if is_bot(a) else a.get("login")
        if len(ev) < 100:
            break
        page += 1
    if actor and gh.permission(repo, actor) in ("admin", "maintain", "write"):
        return actor
    return None


def poll_once(gh, rep=None):
    from .service import queue
    from .plugins.reporters import reporter
    rep = rep or reporter()
    repo, approve = CFG["repo"], CFG["approve_label"]
    for pr in gh.get(f"/repos/{repo}/pulls?state=open&per_page=100"):
        labels = [l["name"] for l in pr["labels"]]
        jobs = wanted(labels)
        if not jobs:
            continue
        sha, n = pr["head"]["sha"], pr["number"]
        ok, why = trusted(pr, repo)
        approver = None
        if not ok:
            if approve in labels:
                approver = label_approver(gh, repo, n, approve)
            if not approver:
                for typ, core in jobs:
                    key = f"{n}:{sha}:{typ}:{core}:waiting"
                    if not db.gh_get(key):
                        rep.pending({"id": 0, "sha": sha, "context": report.context(typ, core), "params": "{}"},
                                    f"waiting for a maintainer's {approve}")
                        db.gh_set(key, True)
                continue
        queued = False
        for typ, core in jobs:
            key = f"{n}:{sha}:{typ}:{core}"
            if db.gh_get(key):
                continue
            for old in db.q("SELECT id FROM jobs WHERE pr=? AND type=? AND core=? AND sha!=? AND status IN "
                            "('queued','waiting-box')", n, typ, core, sha):
                db.conn().execute("UPDATE jobs SET status='cancelling' WHERE id=?", (old["id"],))
            params = {"repo": repo, "pr": n, "cand_sha": sha, "base_branch": pr["base"]["ref"]}
            try:
                jid = queue(typ, core=core, params=params, requester=f"PR label ({approver or why})",
                            pr=n, sha=sha, context=report.context(typ, core))
            except ValueError as e:
                db.gh_set(key, {"skipped": str(e)})
                continue
            db.gh_set(key, {"job": jid})
            db.event(f"PR #{n} {sha[:8]}: {typ} {core} -> job {jid} ({approver or why})", job_id=jid)
            queued = True
        if queued and approver:
            gh.remove_label(repo, n, approve)


def loop():
    while True:
        try:
            gh = GH()
            poll_once(gh)
            db.gh_set("poller-last", {"t": time.time(), "rate_remaining": gh.remaining})
        except GitHubError as e:
            db.gh_set("poller-last", {"t": time.time(), "error": str(e)[:300]})
        except Exception:
            db.event(traceback.format_exc(), level="error")
        time.sleep(CFG["poll_secs"])
