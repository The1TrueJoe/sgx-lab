"""Perf history of the base branch: one single-kit bench per merged commit, published as a public JSON asset.

lab.yaml: history: {core, box, branch (dev), scan_commits (10), repo, tag (lab-data), asset (perf-<core>.json)}.
The poller queues a history bench for each recent commit of the branch that has none yet (one at a time, newest
first); a finished job adds a point; the file is uploaded to a rolling prerelease. Nothing in it names a board
or an address: only the inventory's public_name."""
import json
import time
from . import db, inventory, stats
from .config import CFG

LABELS = {
    "micro-fill": ("Fill, 720x480", "fps", "higher"),
    "micro-fill-blend": ("Fill with blending, 720x480", "fps", "higher"),
    "micro-tex": ("Textured fill, 720x480", "fps", "higher"),
    "micro-verts": ("Vertex throughput", "fps", "higher"),
    "micro-rows": ("Row-order triangles", "fps", "higher"),
    "bigscene-ms": ("Large scene, frame time", "ms", "lower"),
    "es2gears": ("es2gears", "fps", "higher"),
    "drawcpu-us": ("CPU time a draw, state changed every draw", "µs", "lower"),
    "glmark2": ("glmark2 score", "points", "higher"),
}


def conf():
    return CFG.get("history") or {}


def _key(core):
    return f"history:{core}"


def points(core):
    return (db.gh_get(_key(core)) or {}).get("points", [])


def point(job, kit="cand"):
    """A point from a finished history bench: medians and spread per metric, the quiet flag."""
    from .plugins.suites import parse_bench
    import os
    data = parse_bench(os.path.join(job.dir, "out"))
    vals, spread, n = {}, {}, {}
    for m, kits in sorted(data.items()):
        xs = kits.get(kit) or []
        if xs:
            vals[m], spread[m], n[m] = round(stats.median(xs), 3), round(stats.iqr(xs), 3), len(xs)
    if not vals:
        return None
    meta = job.params.get("history_meta") or {}
    q = job.quiet_state
    return {"sha": str(job.params.get("cand_sha", ""))[:8], "date": meta.get("date"), "pr": meta.get("pr"),
            "branch": meta.get("branch", conf().get("branch", "dev")), "values": vals, "spread": spread, "n": n,
            "quiet": bool(q.get("stopped") or q.get("chrt_applied")), "rounds": job.params.get("rounds")}


def document(core):
    b = inventory.box(conf().get("box")) if conf().get("box") else None
    pts = sorted(points(core), key=lambda p: p.get("date") or "")
    ids = [m for m in LABELS if any(m in p["values"] for p in pts)] + sorted({m for p in pts for m in p["values"] if m not in LABELS})
    return {"generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "core": core,
            "board": b["public_name"] if b else "a board",
            "metrics": [{"id": m, "label": LABELS.get(m, (m, "", "higher"))[0], "unit": LABELS.get(m, (m, "", ""))[1],
                         "better": LABELS.get(m, (m, "", "higher"))[2]} for m in ids],
            "points": pts}


def record(job):
    h = conf()
    core = h.get("core") or job.b["core"]
    p = point(job)
    if not p:
        return None
    d = db.gh_get(_key(core)) or {"points": []}
    d["points"] = [x for x in d["points"] if x["sha"] != p["sha"]] + [p]
    db.gh_set(_key(core), d)
    db.gh_set(f"history-done:{core}:{p['sha']}", {"job": job.id})
    return p


def publish(gh=None):
    h = conf()
    core = h.get("core")
    if not (h and core and h.get("repo")):
        return None
    from .github import GH
    gh = gh or GH()
    name = h.get("asset", f"perf-{core}.json")
    data = json.dumps(document(core), indent=1, sort_keys=False).encode()
    url = gh.upload_asset(h["repo"], h.get("tag", "lab-data"), name, data)
    db.gh_set("history-published", {"t": time.time(), "url": url, "points": len(points(core))})
    return url


def scan(gh):
    """Queue a history bench for the newest commits of the branch that have no point and no job yet."""
    h = conf()
    if not (h and h.get("core") and h.get("box") and h.get("repo_src", CFG["repo"])):
        return
    from .service import queue
    if db.gh_get("history-publish-pending") and points(h["core"]):
        try:
            publish(gh)
            db.gh_set("history-publish-pending", False)
        except Exception as e:
            db.gh_set("history-publish-pending", str(e)[:200])
    core, repo, br = h["core"], h.get("repo_src", CFG["repo"]), h.get("branch", "dev")
    busy = db.q("SELECT id FROM jobs WHERE type='bench' AND params LIKE '%\"history\": true%' AND status IN "
                "('queued','resolving','waiting-box','running','cancelling')")
    if busy:
        return
    commits = gh.get(f"/repos/{repo}/commits?sha={br}&per_page={int(h.get('scan_commits', 10))}")
    for c in commits:
        sha = c["sha"]
        if db.gh_get(f"history-done:{core}:{sha[:8]}"):
            continue
        k = f"history-try:{core}:{sha[:8]}"
        t = db.gh_get(k) or {"n": 0}
        if t["n"] >= 2 or time.time() - t.get("t", 0) < 3600:
            continue
        pr = None
        try:
            pulls = gh.get(f"/repos/{repo}/commits/{sha}/pulls")
            pr = pulls[0]["number"] if pulls else None
        except Exception:
            pass
        meta = {"date": c["commit"]["committer"]["date"], "pr": pr, "branch": br}
        params = {"history": True, "cand_sha": sha, "rounds": int(h.get("rounds", 5)), "history_meta": meta,
                  "base_branch": br, "repo": repo}
        try:
            jid = queue("bench", core=core, box=h["box"], params=params, requester="history")
        except ValueError as e:
            db.gh_set(k, {"n": t["n"] + 1, "t": time.time(), "err": str(e)})
            continue
        db.gh_set(k, {"n": t["n"] + 1, "t": time.time(), "job": jid})
        db.event(f"history: {br} {sha[:8]} -> bench job {jid}", job_id=jid)
        return


def noise_floors(core, box=None):
    """{metric: noise % of a run} from the history's own spread, for the board the history is measured on
    (None for another board or too little history: three points at least). Spread is an interquartile range,
    so sigma ~ IQR / 1.349, relative to the median; the median over the points keeps one odd run out."""
    h = conf()
    if not h or (box and h.get("box") != box):
        return {}
    pts = points(core)
    out = {}
    for m in {m for p in pts for m in p["values"]}:
        rel = [p["spread"].get(m, 0) / p["values"][m] * 100.0 / 1.349 for p in pts if p["values"].get(m)]
        if len(rel) >= 3:
            out[m] = round(stats.median(rel), 3)
    return out
