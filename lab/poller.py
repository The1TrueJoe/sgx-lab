"""Watch pull requests for lab labels by polling the REST API (no inbound webhooks).

  gate: <core>         -> gate on a <core> board
  bench: <core>        -> bench (lab/<core>-perf)
  smoke: <core>        -> smoke (lab/<core>-smoke)
  <approve_label>      -> a maintainer's go-ahead for a fork PR whose job label a bot applied;
                          the lab removes it after queueing, so it approves one head only.
  <rerun_label>        -> a maintainer's: run the head's finished jobs again (after an error); removed at once.
PR code never runs on the lab host: jobs fetch CI artifacts (data) and run them on the boards."""
import json
import re
import time
import traceback
from . import diffskip, fastlane, regress, history, media, db, report
from .config import CFG
from .github import GH, GitHubError, token_expiry

LABEL = re.compile(r"^(gate|bench|smoke):\s*(sgx\d{3})$")


def waived(labels):
    """A maintainer's waiver: the PR needs no gate or bench (required-gates counts it as passing)."""
    return CFG.get("waive_label", "gate: waived") in labels


def wanted(labels):
    """[(type, core)] the labels ask for. A waived PR gets no gate or bench."""
    out = [LABEL.match(l).groups() for l in labels if LABEL.match(l)]
    if waived(labels):
        out = [(t, c) for t, c in out if t not in ("gate", "bench")]
    if CFG.get("bench_with_gate"):       # a gated PR gets its perf run too: the fast lane's verdict needs it
        out += [("bench", c) for t, c in out if t == "gate" and ("bench", c) not in out]
    live = CFG.get("live_cores")
    return [(t, c) for t, c in out if live is None or c in live]


def trusted(pr, repo, gh=None):
    """A branch in the repository, or a maintainer's PR, runs on any lab label. A fork PR runs only on a
    label a person applied (label_approver): CI labels fork PRs too, and a bot's label never runs fork code."""
    a = pr["user"]["login"]
    if a in CFG["maintainers"]:
        return True, f"author {a}"
    if gh and a in fastlane.trusted_users(gh, repo, pr["base"]["ref"]):
        return True, f"trusted contributor {a}"
    if pr["head"]["repo"] and pr["head"]["repo"]["full_name"] == repo:
        return True, "branch in the repository"
    return False, f"fork author {a}"


def is_bot(actor):
    return actor.get("type") == "Bot" or (actor.get("login") or "").endswith("[bot]")


def head_first_seen(gh, repo, sha):
    """When CI first saw this head commit (its earliest workflow run), else None. A push starts runs at once, so a
    head with no run before a label was applied was pushed after it."""
    try:
        runs = gh.get(f"/repos/{repo}/actions/runs?head_sha={sha}&per_page=100").get("workflow_runs", [])
    except GitHubError:
        return None
    return min((r["created_at"] for r in runs), default=None)


def label_approver(gh, repo, number, label, allow=(), head=None):
    """Who last applied `label`, if a person with write access (or listed in allow); else None. A label a
    bot applied (or re-applied after a person) never approves fork code. With head (the PR's head sha): only
    if that commit was already on the pull request when the label went on, so a push between a maintainer's
    review and the lab's poll cannot ride on the approval."""
    actor, when, page = None, None, 1
    while page <= 5:
        ev = gh.get(f"/repos/{repo}/issues/{number}/events?per_page=100&page={page}")
        for e in ev:
            if e.get("event") == "labeled" and e.get("label", {}).get("name") == label:
                a = e.get("actor") or {}
                actor, when = (None, None) if is_bot(a) else (a.get("login"), e.get("created_at"))
        if len(ev) < 100:
            break
        page += 1
    if not (actor and (actor in allow or gh.permission(repo, actor) in ("admin", "maintain", "write"))):
        return None
    if head:
        seen = head_first_seen(gh, repo, head)
        if not (seen and when and seen <= when):
            return None
    return actor


STALE = "PR merged/closed/waived"


def stale_reason(row):
    """Why a PR job is moot (merged, closed or waived), from the poller's last look; None if it is live or has
    no PR. Reads the cache only: no API calls, so the scheduler can ask before it starts a job."""
    if not row.get("pr"):
        return None
    st = (db.gh_get("pr-state") or {}).get(str(row["pr"]))
    if not st:
        return None
    if st.get("gone"):
        return st["gone"]
    if st.get("waived") and row["type"] in ("gate", "bench"):
        return "waived"
    return None


def reconcile(gh, open_prs):
    """Cancel queued and waiting jobs whose PR is merged, closed or waived, and note it for jobs still
    running (their result is dropped). Uses the open-PR list the poll fetched; a job's PR missing from it
    costs one GET, once per PR per poll."""
    repo = CFG["repo"]
    open_by = {p["number"]: [l["name"] for l in p["labels"]] for p in open_prs}
    state = {}
    rows = db.q("SELECT * FROM jobs WHERE pr IS NOT NULL AND status IN "
                "('queued','resolving','waiting-box','running')")
    for row in rows:
        n = row["pr"]
        if n in state or json.loads(row["params"] or "{}").get("repo", repo) != repo:
            continue
        if n in open_by:
            state[n] = {"waived": waived(open_by[n])}
            continue
        try:
            info = gh.get(f"/repos/{repo}/pulls/{n}")
        except GitHubError:
            continue
        if not isinstance(info, dict):
            continue
        if info.get("state") == "open":
            state[n] = {"waived": waived([l["name"] for l in info.get("labels", [])])}
        else:
            state[n] = {"gone": "merged" if info.get("merged") or info.get("merged_at") else "closed"}
    db.gh_set("pr-state", {str(k): v for k, v in state.items()})
    for row in rows:
        why = stale_reason(row)
        if why and row["status"] in ("queued", "waiting-box"):
            db.conn().execute("UPDATE jobs SET status='cancelling', phase=? WHERE id=?",
                              (f"{STALE} ({why})", row["id"]))
            db.event(f"PR #{row['pr']} is {why}: job cancelled", job_id=row["id"])


def skip_verdict(gh, repo, pr, core):
    """diffskip.decide with the PR's files (cached per head), and "run" for any API error: a gate that runs
    anyway is the safe direction."""
    n, sha = pr["number"], pr["head"]["sha"]
    try:
        key = f"{n}:{sha}:files"
        fl = db.gh_get(key)
        if fl is None:
            fl = fastlane.files(gh, repo, n)
            db.gh_set(key, fl)
        return diffskip.decide(gh, repo, pr, core, fl)
    except Exception as e:
        db.event(f"PR #{n} {sha[:8]}: diff skip check failed, the gate runs: {e}", level="warn")
        return "run", "check failed", None


def poll_once(gh, rep=None):
    from .service import queue
    from .plugins.reporters import reporter
    rep = rep or reporter()
    repo, approve = CFG["repo"], CFG["approve_label"]
    open_prs = gh.get(f"/repos/{repo}/pulls?state=open&per_page=100")
    reconcile(gh, open_prs)
    for pr in open_prs:
        labels = [l["name"] for l in pr["labels"]]
        jobs = wanted(labels)
        if not jobs:
            continue
        sha, n = pr["head"]["sha"], pr["number"]
        rerun = CFG.get("rerun_label", "lab: rerun")
        if rerun in labels:
            who = label_approver(gh, repo, n, rerun)
            if who:
                for typ, core in jobs:
                    v = db.gh_get(f"{n}:{sha}:{typ}:{core}")
                    j = v and v.get("job") and db.one("SELECT status FROM jobs WHERE id=?", v["job"])
                    if v and not (j and j["status"] in ("queued", "resolving", "waiting-box", "running", "cancelling")):
                        db.conn().execute("DELETE FROM gh WHERE key=?", (f"{n}:{sha}:{typ}:{core}",))
                        db.event(f"PR #{n} {sha[:8]}: {typ} {core} re-run asked by {who}")
            gh.remove_label(repo, n, rerun)
        ok, why = trusted(pr, repo, gh)
        approver, by = None, {}
        if not ok:
            if approve in labels:
                approver = label_approver(gh, repo, n, approve, head=sha)
            if not approver:
                for typ, core in list(jobs):
                    name = next(l for l in labels if LABEL.match(l) and LABEL.match(l).groups() == (typ, core))
                    who = label_approver(gh, repo, n, name, allow=CFG["allow_authors"], head=sha)
                    if who:
                        by[(typ, core)] = f"labeled by {who}"
                        continue
                    jobs.remove((typ, core))
                    key = f"{n}:{sha}:{typ}:{core}:waiting"
                    if not db.gh_get(key):
                        rep.pending({"id": 0, "sha": sha, "context": report.context(typ, core), "params": "{}"},
                                    f"waiting for a maintainer's {approve}")
                        db.gh_set(key, True)
                if not jobs:
                    continue
        queued = False
        for typ, core in jobs:
            why_ = approver or by.get((typ, core)) or why
            key = f"{n}:{sha}:{typ}:{core}"
            if db.gh_get(key):
                continue
            if typ == "gate" and diffskip.conf(core):
                verdict, text, url = skip_verdict(gh, repo, pr, core)
                if verdict == "wait":
                    continue
                if verdict == "skip":
                    diffskip.post(gh, repo, pr, typ, core, text, url)
                    db.gh_set(key, {"skipped": text, "diff": url})
                    db.event(f"PR #{n} {sha[:8]}: {typ} {core} {text} ({url})")
                    continue
            for old in db.q("SELECT id FROM jobs WHERE pr=? AND type=? AND core=? AND sha!=? AND status IN "
                            "('queued','waiting-box')", n, typ, core, sha):
                db.conn().execute("UPDATE jobs SET status='cancelling' WHERE id=?", (old["id"],))
            params = {"repo": repo, "pr": n, "cand_sha": sha, "base_branch": pr["base"]["ref"]}
            try:
                jid = queue(typ, core=core, params=params, requester=f"PR label ({why_})",
                            pr=n, sha=sha, context=report.context(typ, core))
            except ValueError as e:
                db.gh_set(key, {"skipped": str(e)})
                continue
            db.gh_set(key, {"job": jid})
            db.event(f"PR #{n} {sha[:8]}: {typ} {core} -> job {jid} ({why_})", job_id=jid)
            queued = True
        if queued and approver:
            gh.remove_label(repo, n, approve)


def warn_token():
    """One warn event a day once the token is near expiry (lab_health and the dashboard show it always)."""
    w = token_expiry()["warning"]
    day = time.strftime("%Y-%m-%d", time.gmtime())
    if w and db.gh_get("token-warned") != day:
        db.event(w, level="warn")
        db.gh_set("token-warned", day)


def loop():
    while True:
        try:
            gh = GH()
            poll_once(gh)
            db.gh_set("poller-last", {"t": time.time(), "rate_remaining": gh.remaining})
            warn_token()
            try:
                history.scan(gh)
                media.scan(gh)
                fastlane.run(gh)
                regress.scan(gh)
            except GitHubError:
                raise
            except Exception:
                day = time.strftime("%Y-%m-%d", time.gmtime())
                if db.gh_get("history-err") != day:
                    db.gh_set("history-err", day)
                    db.event("history scan: " + traceback.format_exc(), level="warn")
        except GitHubError as e:
            db.gh_set("poller-last", {"t": time.time(), "error": str(e)[:300]})
        except Exception:
            db.event(traceback.format_exc(), level="error")
        time.sleep(CFG["poll_secs"])
