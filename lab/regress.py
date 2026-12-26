"""Safety net after merge: the nightly dev run against the previous nightly, and a bisect on a regression.

lab.yaml: regress: {core, box, branch, repo, hour_utc (4), gap_hours (20), rounds (5), max_steps (8), revert (true)}.
Once a day, past hour_utc, the newest history point is compared with the newest point at least gap_hours older,
metric by metric, against the band history.noise_floors() gives (3x the board's own noise, at least 1%). A
metric worse beyond its band starts a bisect over the commits between the two points: each step queues an A/B
job of the known-good commit against the middle one and narrows to the half the slowdown is in. The culprit gets
one issue with the numbers and a draft revert PR (GitHub's revertPullRequest). Nothing here merges: the revert
waits for a human."""
import json
import time
from . import db, history, inventory
from .config import CFG


def conf():
    return CFG.get("regress") or {}


def _key(core):
    return f"regress:{core}"


def worse(p_old, p_new, floors, lower_better, min_pct=1.0, k=3.0):
    """{metric: change %} of the metrics that got worse beyond their band between two history points."""
    out = {}
    for m, new in p_new["values"].items():
        old = p_old["values"].get(m)
        if not old:
            continue
        band = max(min_pct, k * floors.get(m, 0.0))
        d = (new - old) / abs(old) * 100.0
        bad = d > band if m in lower_better else d < -band
        if bad:
            out[m] = round(d, 2)
    return out


def lower_better():
    return {m for m, v in history.LABELS.items() if v[2] == "lower"}


def next_step(st):
    """The state after its pending step's verdict is in: ('done', culprit) or ('step', mid_index)."""
    lo, hi = st["lo"], st["hi"]
    if hi - lo <= 1:
        return "done", hi
    return "step", (lo + hi) // 2


def apply_verdict(st, slower):
    """The step at st['mid'] compared commits[lo] with commits[mid]: slower puts the culprit at or before mid."""
    if slower:
        st["hi"] = st["mid"]
    else:
        st["lo"] = st["mid"]
    st["steps"].append({"mid": st["commits"][st["mid"]][:8], "slower": slower})
    st["mid"] = None


def _public(b):
    return inventory.public_board(b)


def _table(st):
    lines = ["| Metric | Before | After | Change |", "|---|---|---|---|"]
    for m, d in sorted(st["worse"].items()):
        lines.append(f"| {m} | {st['old']['values'][m]} | {st['new']['values'][m]} | {d:+.1f}% |")
    return "\n".join(lines)


def report(gh, st):
    """One issue and a draft revert PR for the culprit; returns the summary kept in the state."""
    c = conf()
    repo = c.get("repo", CFG["repo"])
    sha = st["commits"][st["hi"]]
    pr = None
    try:
        pulls = gh.get(f"/repos/{repo}/commits/{sha}/pulls")
        pr = pulls[0] if pulls else None
    except Exception:
        pass
    b = inventory.box(c["box"])
    steps = "\n".join(f"- `{s['mid']}`: {'slower' if s['slower'] else 'not slower'} than the commit before it in the range"
                      for s in st["steps"]) or "- only one commit in the range"
    body = (f"The nightly {c.get('branch', 'dev')} run on {_public(b)} is slower than the one before it.\n\n"
            f"Before `{st['old']['sha']}`, after `{st['new']['sha']}`:\n\n{_table(st)}\n\n"
            f"Bisect of the {len(st['commits']) - 1} commits in between, one A/B job per step:\n{steps}\n\n"
            + (f"Culprit: `{sha[:12]}`" if st["hi"] - st["lo"] <= 1 else
               f"Step budget used up: the slowdown is in the {st['hi'] - st['lo']} commits after `{st['commits'][st['lo']][:12]}`"
               f" up to `{sha[:12]}`")
            + (f", merged by #{pr['number']} ({pr['title']})" if pr else "") + ".\n\n")
    revert = None
    if c.get("revert", True) and pr:
        try:
            q = ("mutation($id: ID!, $t: String!, $b: String!) { revertPullRequest(input: {pullRequestId: $id, "
                 "title: $t, body: $b, draft: true}) { revertPullRequest { number url } } }")
            r = gh.req("POST", "/graphql", {"query": q, "variables": {
                "id": pr["node_id"], "t": f"Revert \"{pr['title']}\"",
                "b": f"Reverts #{pr['number']}: it slowed the nightly run (table in the issue). A draft: "
                     f"a person decides, the lab never merges a revert.\n\n{_table(st)}"}})
            rp = (((r or {}).get("data") or {}).get("revertPullRequest") or {}).get("revertPullRequest")
            if rp:
                revert = rp
            else:
                st["revert_error"] = json.dumps((r or {}).get("errors"))[:200]
        except Exception as e:
            st["revert_error"] = str(e)[:200]
    body += (f"Draft revert: {revert['url']}\n" if revert else
             f"No revert PR opened ({st.get('revert_error', 'no merged PR found for the commit')[:120]}); "
             f"`git revert {sha[:12]}` does it.\n")
    body += "\nThe lab does not merge a revert: it waits for a person."
    issue = gh.req("POST", f"/repos/{repo}/issues", {"title": f"Perf regression on {c.get('branch', 'dev')}: {sha[:8]}"
                   + (f" (#{pr['number']})" if pr else ""), "body": body})
    return {"issue": issue and issue.get("number"), "revert": revert and revert.get("number")}


def _job_slower(jid):
    r = db.one("SELECT status, result FROM jobs WHERE id=?", jid)
    if not r or r["status"] not in ("done", "error", "failed", "cancelled"):
        return None
    res = json.loads(r["result"] or "{}")
    return r["status"] == "done" and not res.get("rc") and res.get("perf") == "slower"


def start(gh, core, old, new):
    c = conf()
    repo = c.get("repo", CFG["repo"])
    cmp_ = gh.get(f"/repos/{repo}/compare/{old['sha']}...{new['sha']}")
    commits = [old["sha"]] + [x["sha"] for x in cmp_.get("commits", [])]
    if len(commits) < 2:
        commits.append(new["sha"])
    return {"core": core, "old": old, "new": new, "commits": commits, "lo": 0, "hi": len(commits) - 1,
            "mid": None, "job": None, "steps": [], "worse": {}, "t": time.time()}


def scan(gh):
    c = conf()
    if not (c and c.get("core") and c.get("box")):
        return
    core = c["core"]
    st = db.gh_get(_key(core)) or {}
    act = st.get("active")
    if act:
        _advance(gh, core, st, act)
        return
    now = time.gmtime()
    today = time.strftime("%Y-%m-%d", now)
    if now.tm_hour < int(c.get("hour_utc", 4)) or st.get("checked") == today:
        return
    pts = sorted(history.points(core), key=lambda p: p.get("date") or "")
    st["checked"] = today
    if len(pts) >= 2:
        new = pts[-1]
        gap = float(c.get("gap_hours", 20)) * 3600
        t = lambda p: time.mktime(time.strptime(p["date"], "%Y-%m-%dT%H:%M:%SZ"))
        olds = [p for p in pts[:-1] if t(new) - t(p) >= gap]
        if olds and new["sha"] != st.get("last_new"):
            old = olds[-1]
            w = worse(old, new, history.noise_floors(core, c["box"]), lower_better())
            st["last_new"] = new["sha"]
            if w:
                act = start(gh, core, old, new)
                act["worse"] = w
                st["active"] = act
                db.event(f"regress: {core} {old['sha']} -> {new['sha']}: {', '.join(w)}; bisecting {len(act['commits']) - 1} commits")
    db.gh_set(_key(core), st)
    if st.get("active"):
        _advance(gh, core, st, st["active"])


def _advance(gh, core, st, act):
    from .mcp import ab_bench
    c = conf()
    if act.get("job"):
        slower = _job_slower(act["job"])
        if slower is None:
            return
        apply_verdict(act, slower)
        act["job"] = None
    kind, v = next_step(act)
    if kind == "step" and len(act["steps"]) < int(c.get("max_steps", 8)):
        act["mid"] = v
        act["job"] = ab_bench(act["commits"][act["lo"]], act["commits"][v], box=c["box"], core=core,
                              rounds=int(c.get("rounds", 5)), secs=5, suites=["sgx-bench"], requester="regress")
        db.event(f"regress: bisect step {len(act['steps']) + 1}: {act['commits'][act['lo']][:8]} vs {act['commits'][v][:8]} -> job {act['job']}")
    else:
        try:
            act["reported"] = report(gh, act)
        except Exception as e:
            db.event(f"regress: report failed: {e}", level="warn")
            return                      # retried next poll
        st.setdefault("done", []).append({k: act[k] for k in ("old", "new", "reported", "steps")} | {"culprit": act["commits"][act["hi"]][:8]})
        st["active"] = None
        db.event(f"regress: culprit {act['commits'][act['hi']][:8]}, issue {act['reported']['issue']}")
    db.gh_set(_key(core), st)
