"""MCP server (stdio, newline-delimited JSON-RPC 2.0) for Claude Code. Runs on the lab host as sgxlab,
started over ssh from the Mac. Reads/writes the lab db; the service does the work."""
import json
import re
import os
import sys
import time
from . import db, inventory, leases, service
from .config import CFG

VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]


def _job(jid):
    r = db.one("SELECT * FROM jobs WHERE id=?", jid)
    if not r:
        raise ValueError(f"no job {jid}")
    r["params"] = json.loads(r["params"] or "{}")
    r["result"] = json.loads(r["result"]) if r["result"] else None
    for k in ("created", "started", "finished"):
        if r.get(k):
            r[k] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r[k]))
    return r


def list_boxes():
    out = []
    for n, b in inventory.boxes().items():
        row = db.one("SELECT * FROM boxes WHERE name=?", n) or {}
        lease = leases.get(n)
        pl = {k: inventory.conf(b, k).get("plugin") for k in ("discovery", "transport", "power", "board")}
        out.append({"box": n, "core": b["core"], "soc": b["soc"], "ip": row.get("ip"),
                    "health": row.get("health", "ok"), "note": row.get("note"),
                    "lease": leases._desc(lease, time.time()), "line": leases.line(n),
                    "plugins": pl, "suites": sorted(b["suites"]), "sources": sorted(b["sources"])})
    return out


def box_status(box, live=True):
    b = inventory.box(box)
    st = next(x for x in list_boxes() if x["box"] == box)
    st["policy"] = b.get("policy")
    st["flash_budget_bytes"] = inventory.plugin(b, "board").flash_budget_bytes
    st["hazards"] = b.get("hazards")
    st["events"] = db.q("SELECT ts, level, msg FROM events WHERE box=? ORDER BY id DESC LIMIT 10", box)
    if live:
        try:
            bx = inventory.plugin(b, "transport")
            st["live"] = bx.out("uname -r; uptime; cat /proc/cmdline; grep -c . /proc/modules; "
                                "grep -E 'MemAvailable' /proc/meminfo; ls /dev/dri 2>/dev/null | tr '\\n' ' '; "
                                "ls /tmp/sgxlab 2>/dev/null | tr '\\n' ' '", timeout=30)
        except Exception as e:
            st["live"] = f"unreachable: {e}"
    return st


def queue_job(type, core=None, box=None, pr=None, cand_sha=None, cand_run=None, base_sha=None, base_run=None,
              base_branch="dev", params=None, requester="mcp"):
    p = dict(params or {})
    for k, v in (("pr", pr), ("cand_sha", cand_sha), ("cand_run", cand_run), ("base_sha", base_sha),
                 ("base_run", base_run), ("base_branch", base_branch)):
        if v:
            p[k] = v
    if type in ("gate", "bench") and not (cand_sha or cand_run or pr or p.get("cand_art_dir")):
        raise ValueError("gate/bench need a candidate: pr, cand_sha or cand_run")
    sha, ctx = None, None
    if pr and not cand_sha and not cand_run:
        from .github import GH
        prj = GH().get(f"/repos/{CFG['repo']}/pulls/{pr}")
        p["cand_sha"] = sha = prj["head"]["sha"]
        p["base_branch"] = prj["base"]["ref"]
    if p.get("post_status") and (sha or p.get("cand_sha")):
        sha = sha or p["cand_sha"]
        from .report import context
        ctx = context(type, core or inventory.box(box)["core"])
    return {"job": service.queue(type, core=core, box=box, params=p, requester=requester, pr=pr, sha=sha, context=ctx)}


def ab_bench(base, cand, box=None, core=None, rounds=6, secs=5, suites=None, apps=None, params=None, requester="mcp"):
    """A/B bench of any two builds in one boot, rounds alternating ABBA. base and cand each name a CI build:
    a commit SHA (its mesa-debian.yml run), a run id (digits), or `dev`/`main`-style branch name (base only:
    the latest good run). Not tied to a PR; nothing is posted unless params.post_status."""
    p = dict(params or {}, rounds=int(rounds), secs=int(secs))
    if suites:
        p["suites"] = list(suites)
    if apps:
        p["apps"] = list(apps)
    args = {}
    for side, v in (("base", base), ("cand", cand)):
        v = str(v)
        if v.isdigit() and len(v) > 8:
            args[f"{side}_run"] = int(v)
        elif re.fullmatch(r"[0-9a-f]{7,40}", v):
            args[f"{side}_sha"] = v
        elif side == "base" and re.fullmatch(r"[\w./-]+", v):
            args["base_branch"] = v
        else:
            raise ValueError(f"{side}: give a commit SHA, a run id{' or a branch' if side == 'base' else ''}")
    return queue_job("bench", core=core, box=box, params=p, requester=requester, **args)


def bench_report(job, spread=True):
    """A finished bench as a table: per metric the base and candidate medians, the change, the spread (min to
    max over the rounds) and the verdict."""
    r = _job(job)
    res = json.loads(r["result"]) if isinstance(r.get("result"), str) else (r.get("result") or {})
    if not res.get("metrics"):
        return {"job": job, "status": r["status"], "error": r.get("error"), "note": "no metrics yet"}
    rows = []
    for m, v in res["metrics"].items():
        rows.append({"metric": m, "base": v.get("base"), "cand": v.get("cand"), "change_pct": v.get("delta_pct"),
                     "noise_pct": v.get("noise_pct"), "n": [v.get("n_base"), v.get("n_cand")],
                     **({"range_base": v.get("range_base"), "range_cand": v.get("range_cand")} if spread else {}),
                     "verdict": v["verdict"]})
    inc = f"stopped early (rc {res['rc']}): fewer rounds than asked, do not trust the verdicts" if res.get("rc") else None
    return {"job": job, "status": r["status"], "incomplete": inc, "builds": res.get("builds"), "quiet": res.get("quiet"),
            "rounds": rows[0]["n"][0] if rows else 0, "metrics": rows,
            "rule": "medians; a change counts beyond max(2%, 3x noise); noise = 1.4826 x MAD"}


def job_status(job):
    r = _job(job)
    r["events"] = db.q("SELECT ts, level, msg FROM events WHERE job_id=? ORDER BY id DESC LIMIT 8", job)
    return r


def list_jobs(limit=20, status=None):
    rows = db.q("SELECT id, type, core, box, status, phase, pr, sha, created, error FROM jobs " +
                ("WHERE status=? " if status else "") + "ORDER BY id DESC LIMIT ?", *([status] if status else []), limit)
    for r in rows:
        r["created"] = time.strftime("%m-%dT%H:%MZ", time.gmtime(r["created"]))
        r["sha"] = (r["sha"] or "")[:8]
    return rows


def job_logs(job, which="lab", tail=80):
    d = os.path.join(CFG["jobs_dir"], str(job))
    if which == "files":
        out = []
        for root, _, fs in os.walk(d):
            for f in fs:
                p = os.path.join(root, f)
                out.append(f"{os.path.relpath(p, d)} {os.path.getsize(p)}")
        return "\n".join(sorted(out))
    if which == "events":
        return "\n".join(f"{time.strftime('%H:%M:%S', time.gmtime(e['ts']))} {e['level']} {e['msg']}"
                         for e in db.q("SELECT * FROM events WHERE job_id=? ORDER BY id", job)[-tail:])
    name = {"lab": "lab.log", "board": "board.log", "dmesg": "dmesg-after.txt", "dmesg-before": "dmesg-before.txt",
            "dmesg-wedge": "dmesg-wedge.txt"}.get(which, which)
    p = os.path.realpath(os.path.join(d, name))
    if not p.startswith(os.path.realpath(d) + os.sep) or not os.path.isfile(p):
        raise ValueError(f"no {which} for job {job} (try which=files)")
    lines = open(p, errors="replace").read().splitlines()
    return "\n".join(lines[-int(tail):])


def cancel_job(job):
    r = db.one("SELECT status FROM jobs WHERE id=?", job)
    if not r or r["status"] not in service.ACTIVE:
        return {"job": job, "status": r and r["status"], "note": "not active"}
    db.conn().execute("UPDATE jobs SET status='cancelling' WHERE id=?", (job,))
    return {"job": job, "status": "cancelling"}


def power_cycle(box, reason, lease=None):
    """An explicit action: allowed only where the power plugin's own config allows it, never while a job
    runs on the board, and while a session holds it only by that session (its lease id)."""
    b = inventory.box(box)
    cur = leases.get(box)
    if cur and cur["kind"] == "interactive" and cur["lease_id"] != lease:
        raise ValueError(f"{box} is held by {cur['holder']}: only that lease may cycle it")
    lease = cur
    if lease and lease.get("job_id"):
        j = db.one("SELECT status FROM jobs WHERE id=?", lease["job_id"])
        if j and j["status"] in ("running", "cancelling"):
            raise ValueError(f"{box} is running job {lease['job_id']}: cancel it first")
    return inventory.plugin(b, "power").cycle(f"explicit: {reason}", b["policy"].get("power_off_secs", 12))


def clear_attention(box, note):
    leases.set_health(box, "ok", f"cleared: {note}")
    lease = leases.get(box)
    if lease and lease["job_id"]:
        j = db.one("SELECT status FROM jobs WHERE id=?", lease["job_id"])
        if j and j["status"] not in service.ACTIVE:
            leases.release(box, lease["job_id"])
    leases.expire()     # a session's lease past its time goes now that the board is ok
    return box_status(box, live=False)


def acquire_board(box, holder, purpose="", ttl_min=60, wait_s=0):
    return leases.acquire(box, holder, purpose, ttl_min, wait_s)


def renew_board(lease, ttl_min=None):
    return leases.renew(lease, ttl_min)


def release_board(lease, attention=None):
    return leases.release_lease(lease, attention)


def my_leases(holder=None):
    return leases.mine(holder)


def wear_report(box=None):
    out = {}
    for n, b in inventory.boxes().items():
        if box and n != box:
            continue
        rows = db.q("SELECT ts, job_id, metric, value FROM wear WHERE box=? ORDER BY id DESC LIMIT 200", n)
        life = next((json.loads(r["value"]) for r in rows if r["metric"] == "emmc_life"), None)
        per_job = {}
        for r in rows:
            if r["metric"].startswith(("bytes_written:", "charged:")) or r["metric"] == "ramboot_hook_bytes":
                per_job.setdefault(r["job_id"], {})[r["metric"]] = json.loads(r["value"])
        out[n] = {"device": b.get("storage", {}).get("device"),
                  "flash_budget_bytes": inventory.plugin(b, "board").flash_budget_bytes, "never_write": b.get("storage", {}).get("never_write"),
                  "notes": b.get("storage", {}).get("wear_notes"), "life_fields": life,
                  "per_job_bytes": dict(sorted(per_job.items(), reverse=True)[:20])}
    return out


def results_diff(job, other=None, kind="regressions", limit=100):
    a = _job(job)
    if other is None:
        res = a["result"] or {}
        if a["type"] == "gate":
            return {m: {"cases": v["cases"], kind: v.get(kind, [])[:limit]} for m, v in res.get("lists", {}).items()}
        return res
    b = _job(other)
    ra, rb = a["result"] or {}, b["result"] or {}
    if a["type"] == b["type"] == "bench":
        return {m: {"a": ra["metrics"].get(m, {}).get("cand"), "b": rb["metrics"].get(m, {}).get("cand")}
                for m in set(ra.get("metrics", {})) | set(rb.get("metrics", {}))}
    from .plugins.suites import read_csv
    out = {}
    for m in (ra.get("lists") or {}):
        sub = m[len("dEQP-"):].lower() if m.startswith("dEQP-") else m
        x = read_csv(os.path.join(CFG["jobs_dir"], str(job), "out", f"{sub}-cand", "results.csv"))
        y = read_csv(os.path.join(CFG["jobs_dir"], str(other), "out", f"{sub}-cand", "results.csv"))
        d = [f"{t}: {x.get(t)} -> {y.get(t)}" for t in sorted(set(x) | set(y)) if x.get(t) != y.get(t)]
        out[m] = {"differ": len(d), "cases": d[:limit]}
    return out


def lab_health():
    hb = db.gh_get("service-heartbeat")
    return {"service_heartbeat_age_s": round(time.time() - hb) if hb else None, "poller": db.gh_get("poller-last"),
            "reporter": CFG.get("reporter"), "live_cores": CFG.get("live_cores"),
            "github_token": __import__("lab.github", fromlist=["token_expiry"]).token_expiry(),
            "plugins": __import__("lab.plugins", fromlist=["available"]).available(),
            "leases": leases.mine(),
            "active_jobs": db.q("SELECT id, type, box, status, phase FROM jobs WHERE status IN "
                                "('queued','resolving','waiting-box','running','cancelling')")}


S = lambda **p: {"type": "object", "properties": p}
STR, INT, OBJ = {"type": "string"}, {"type": "integer"}, {"type": "object"}
TOOLS = {
    "list_boxes": (list_boxes, "Boards: core, SoC, address, health, lease, plugins, suites, sources.", S()),
    "box_status": (box_status, "One board in detail with a live check, policy, flash budget, hazards, recent events.",
                   {**S(box=STR, live={"type": "boolean"}), "required": ["box"]}),
    "queue_job": (queue_job, "Queue gate|bench|smoke|custom. gate/bench: pr, cand_sha or cand_run vs base_branch "
                  "(default dev) or base_sha/base_run. params: kind (userspace|kernel), suites, mods, filter, rounds, script, "
                  "runs {role: {base, cand}}, post_status (bool). Give core (sgx545...) or box.",
                  {**S(type=STR, core=STR, box=STR, pr=INT, cand_sha=STR, cand_run=INT, base_sha=STR, base_run=INT,
                       base_branch=STR, params=OBJ, requester=STR), "required": ["type"]}),
    "ab_bench": (ab_bench, "A/B bench of any two CI builds in one boot (alternating rounds), medians and spread. "
                 "base/cand: a commit SHA, a run id, or (base) a branch like dev. box or core; rounds (6), secs (5), "
                 "suites (sgx-bench, glmark2, x-apps...), apps (names for x-apps/app-fps), params. Not tied to a PR. "
                 "Read it with bench_report.", {**S(base=STR, cand=STR, box=STR, core=STR, rounds=INT, secs=INT,
                 suites={"type": "array", "items": STR}, apps={"type": "array", "items": STR}, params=OBJ,
                 requester=STR), "required": ["base", "cand"]}),
    "bench_report": (bench_report, "A finished bench job as a table: medians, change, spread (min to max), verdict "
                     "per metric.", {**S(job=INT, spread={"type": "boolean"}), "required": ["job"]}),
    "job_status": (job_status, "A job: status, phase, params, result, latest events.", {**S(job=INT), "required": ["job"]}),
    "list_jobs": (list_jobs, "Recent jobs, newest first.", S(limit=INT, status=STR)),
    "job_logs": (job_logs, "Tail of a job's logs: which=lab|board|dmesg|dmesg-before|events|files or a file path "
                 "under the job dir (out/gles3-cand/failures.csv...).", {**S(job=INT, which=STR, tail=INT), "required": ["job"]}),
    "cancel_job": (cancel_job, "Cancel a queued or running job (the board script is killed).", {**S(job=INT), "required": ["job"]}),
    "acquire_board": (acquire_board, "Take a board for this session: one lease per board, in one first-come line "
                      "with lab jobs. holder = this session's name; purpose = what you will do; ttl_min (default 60, "
                      "max 720): the lease expires unless renewed; wait_s (max 600) waits in line. Returns the lease "
                      "id, or who holds the board and your place in line (ask again within 150 s to keep it).",
                      {**S(box=STR, holder=STR, purpose=STR, ttl_min=INT, wait_s=INT), "required": ["box", "holder", "purpose"]}),
    "renew_board": (renew_board, "Extend a lease by its ttl (or ttl_min). Renew well before it runs out.",
                    {**S(lease=STR, ttl_min=INT), "required": ["lease"]}),
    "release_board": (release_board, "Give the board back. On an oops, a wedge or a board that does not come back, "
                      "pass attention=<what happened> instead: the board stays held (needs_attention) until a human "
                      "clears it. Never reboot -f or sysrq it.", {**S(lease=STR, attention=STR), "required": ["lease"]}),
    "my_leases": (my_leases, "Interactive leases and places in line, for one holder or all.", S(holder=STR)),
    "power_cycle": (power_cycle, "Power-cycle a board through its power plugin. Refused unless the site's plug list "
                    "allows that plug for that board, while a job runs on it, and while a session holds it unless "
                    "lease is that session's.", {**S(box=STR, reason=STR, lease=STR), "required": ["box", "reason"]}),
    "clear_attention": (clear_attention, "After a human looked at a board marked needs_attention: mark it ok and drop "
                        "the dead job's lease.", {**S(box=STR, note=STR), "required": ["box", "note"]}),
    "wear_report": (wear_report, "Flash wear: budget, eMMC life fields where exposed, bytes written and charged per job.", S(box=STR)),
    "results_diff": (results_diff, "Gate details (kind=regressions|fixes|flaky|changed), or compare two jobs' candidate "
                     "results.", {**S(job=INT, other=INT, kind=STR, limit=INT), "required": ["job"]}),
    "lab_health": (lab_health, "Service heartbeat, poller, reporter, token expiry, plugins, session leases, active jobs.", S()),
}


def handle(msg):
    m, mid = msg.get("method"), msg.get("id")
    if m == "initialize":
        v = msg.get("params", {}).get("protocolVersion")
        return {"protocolVersion": v if v in VERSIONS else VERSIONS[0], "capabilities": {"tools": {}},
                "serverInfo": {"name": "sgx-lab", "version": "0.2.0"},
                "instructions": "sgx-lab runs powervr_sgx board tests (gate, bench, smoke, custom) on the lab's boards. "
                                "Queue jobs instead of ssh-ing to boards; to work on a board yourself, acquire_board first, "
                                "renew it while you work and release it when done. Poll sparingly (every few minutes)."}
    if m == "ping":
        return {}
    if m == "tools/list":
        return {"tools": [{"name": n, "description": d, "inputSchema": s} for n, (_, d, s) in TOOLS.items()]}
    if m == "tools/call":
        name = msg["params"]["name"]
        args = msg["params"].get("arguments") or {}
        if name not in TOOLS:
            raise KeyError(f"unknown tool {name}")
        try:
            r = TOOLS[name][0](**args)
            text = r if isinstance(r, str) else json.dumps(r, indent=1, default=str)
            return {"content": [{"type": "text", "text": text}]}
        except Exception as e:
            return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
    if mid is None:
        return None
    raise KeyError(f"method not found: {m}")


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid = msg.get("id")
        try:
            res = handle(msg)
            if mid is None:
                continue
            out = {"jsonrpc": "2.0", "id": mid, "result": res}
        except KeyError as e:
            out = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": str(e)}}
        except Exception as e:
            out = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}}
        sys.stdout.write(json.dumps(out, default=str) + "\n")
        sys.stdout.flush()
