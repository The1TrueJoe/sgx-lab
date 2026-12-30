"""The lab service: scheduler, job threads, GitHub poller, boot HTTP server."""
import json
import threading
import time
import traceback
from .config import CFG
from . import db, httpd, inventory, leases, poller, terminal
from .poller import STALE
from .plugins import sources
from .plugins.reporters import reporter
from .jobs.base import OOPS_RE, reap_cmd, run_job
from .jobs.bench import Bench
from .jobs.capture import Capture
from .jobs.custom import Custom
from .jobs.gate import Gate
from .jobs.smoke import Smoke

TYPES = {"gate": Gate, "bench": Bench, "smoke": Smoke, "custom": Custom, "capture": Capture}
ACTIVE = ("queued", "resolving", "waiting-box", "running", "cancelling")
_threads = {}


def queue(type_, core=None, box=None, params=None, requester="mcp", pr=None, sha=None, context=None):
    if type_ not in TYPES:
        raise ValueError(f"job type must be one of {', '.join(TYPES)}")
    if box:
        b = inventory.box(box)
        core = core or b["core"]
        if b["core"] != core:
            raise ValueError(f"{box} is {b['core']}, not {core}")
    if not core:
        raise ValueError("give a core or a box")
    if not inventory.boxes_for_core(core):
        raise ValueError(f"no board with core {core}")
    p = dict(params or {})
    if not _candidates({"type": type_, "core": core, "box": box, "params": json.dumps(p)}):
        raise ValueError(f"no {core} board can run this {type_} (suites, sources or boot plugin)")
    with db.tx() as c:
        cur = c.execute("INSERT INTO jobs(type, core, box, status, params, requester, pr, sha, context, created) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (type_, core, box, "queued", json.dumps(p), requester, pr, sha, context, time.time()))
        jid = cur.lastrowid
    db.event(f"queued {type_} {core}{' on ' + box if box else ''} by {requester}", job_id=jid)
    reporter().pending(db.one("SELECT * FROM jobs WHERE id=?", jid))
    return jid


def set_status(jid, status, **kw):
    sets = ", ".join(f"{k}=?" for k in kw)
    db.conn().execute(f"UPDATE jobs SET status=?{', ' + sets if sets else ''} WHERE id=?",
                      (status, *kw.values(), jid))


def _obj(row, b):
    return TYPES[row["type"]](row, b)


def _resolve(row):
    jid = row["id"]
    try:
        some = _candidates(row)[0]
        _obj(row, some).resolve()
        p = json.loads(db.one("SELECT params FROM jobs WHERE id=?", jid)["params"])
        p["waiting_since"] = time.time()
        db.conn().execute("UPDATE jobs SET params=? WHERE id=?", (json.dumps(p), jid))
        set_status(jid, "waiting-box", phase="waiting for a board")
    except sources.NotReady as e:
        p = json.loads(db.one("SELECT params FROM jobs WHERE id=?", jid)["params"])
        p["retry_at"] = time.time() + 300
        p["tries"] = p.get("tries", 0) + 1
        if p["tries"] > 24:
            finish(jid, "failed", error=f"no CI build after 2 h: {e}")
            return
        db.conn().execute("UPDATE jobs SET status='queued', phase=?, params=? WHERE id=?",
                          (f"waiting for CI: {e}", json.dumps(p), jid))
    except Exception as e:
        db.event(traceback.format_exc(), job_id=jid, level="error")
        finish(jid, "failed", error=f"resolve: {type(e).__name__}: {e}")


def _run(row, b):
    jid = row["id"]
    job = _obj(row, b)
    status, err = run_job(job)
    keep = leases.health(b["name"])[0] != "ok"
    db.conn().execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(job.result), jid))
    finish(jid, status, error=err, keep_lease=keep, board=b, result=job.result)


def finish(jid, status, error=None, keep_lease=False, board=None, result=None):
    set_status(jid, status, finished=time.time(), error=error)
    leases.unwait(jid)
    row = db.one("SELECT * FROM jobs WHERE id=?", jid)
    if row["box"] and not keep_lease:
        leases.release(row["box"], jid)
    db.event(f"job {status}{': ' + error if error else ''}", job_id=jid, box=row["box"],
             level="info" if status == "done" else "warn")
    try:
        b = board or (inventory.box(row["box"]) if row["box"] else None)
    except KeyError:
        b = None
    why = poller.stale_reason(row)
    if why:
        db.event(f"PR #{row['pr']} is {why}: result not posted", job_id=jid)
        return
    reporter().post(row, status, result if result is not None else json.loads(row.get("result") or "{}"), b)


def _fits(b, type_, p):
    if type_ in ("gate", "bench"):
        shape = "cases" if type_ == "gate" else "metrics"
        if not inventory.suites_of(b, shape) or not b["sources"].get("userspace"):
            return False
    if type_ == "capture" and not any(x[1].plugin_name == "x-apps" for x in inventory.suites_of(b, "metrics")):
        return False
    if type_ == "smoke" and "smoke" not in b["suites"]:
        return False
    if type_ == "custom" and p.get("with_kits") and not b["sources"].get("userspace"):
        return False
    if p.get("kind") == "kernel":
        if not inventory.plugin(b, "board").boots_kernels or not b["sources"].get("kernel"):
            return False
        want = p.get("kernel_artifact")
        if want and b["sources"]["kernel"].get("artifact") != want:
            return False
    return True


def _candidates(row):
    p = json.loads(row["params"] or "{}")
    bs = [inventory.box(row["box"])] if row["box"] else inventory.boxes_for_core(row["core"])
    return [b for b in bs if _fits(b, row["type"], p)]


def tick():
    now = time.time()
    for row in db.q("SELECT * FROM jobs WHERE status IN ('queued','waiting-box','cancelling') ORDER BY id"):
        jid = row["id"]
        if row["status"] == "cancelling" and jid not in _threads:
            lease = db.one("SELECT box FROM leases WHERE job_id=?", jid)
            if lease:
                leases.release(lease["box"], jid)
            stale = (row["phase"] or "").startswith(STALE)
            finish(jid, "cancelled", error=row["phase"] if stale else "cancelled before it ran")
            continue
        if row["status"] == "queued":
            p = json.loads(row["params"] or "{}")
            if p.get("retry_at", 0) > now or jid in _threads:
                continue
            set_status(jid, "resolving", phase="fetching artifacts")
            t = threading.Thread(target=_resolve, args=(row,), name=f"resolve-{jid}", daemon=True)
            _threads[jid] = t
            t.start()
            continue
        if row["status"] == "waiting-box" and jid not in _threads:
            mine = db.one("SELECT * FROM leases WHERE job_id=?", jid)
            ws = json.loads(row["params"] or "{}").get("waiting_since", now)
            if not mine and now - ws > CFG.get("wait_box_hours", 8) * 3600:
                # a status never stays pending for ever: give up, a maintainer re-runs it (lab: rerun)
                finish(jid, "error", error=f"no board free for {CFG.get('wait_box_hours', 8)} h ({row['phase']})")
                continue
            why = poller.stale_reason(row)
            if why and not mine:
                set_status(jid, "waiting-box", phase=f"{STALE} ({why})")
                finish(jid, "cancelled", error=f"{STALE} ({why})")
                continue
            if not mine and db.gh_get("drain"):
                continue                      # sgx-lab drain on: nothing new starts, so a deploy can restart cleanly
            cands = [inventory.box(mine["box"])] if mine else _candidates(row)
            held = []
            for b in cands:
                st = leases.try_acquire(b["name"], jid, f"sgx-lab job {jid} ({row['type']})")
                if st == "granted":
                    leases.unwait(jid)
                    db.conn().execute("UPDATE jobs SET box=?, status='running', started=? WHERE id=?",
                                      (b["name"], now, jid))
                    row = db.one("SELECT * FROM jobs WHERE id=?", jid)
                    t = threading.Thread(target=_run, args=(row, b), name=f"job-{jid}", daemon=True)
                    _threads[jid] = t
                    t.start()
                    break
                l = leases.get(b["name"])
                why = l["holder"][:60] if l else ("needs attention" if leases.health(b["name"])[0] != "ok"
                                                  else "others first in line")
                held.append(f"{b['name']} ({why})")
            else:
                if held:
                    db.conn().execute("UPDATE jobs SET phase=? WHERE id=?", ("in line for " + ", ".join(held), jid))
    leases.expire()
    for jid, t in list(_threads.items()):
        if not t.is_alive():
            del _threads[jid]


def recover():
    """After a restart: resolving -> queued; running jobs are lost: hold their board, and where the job was in its
    suite (not booting a kernel) have a thread stop its script and release the board if dmesg is clean."""
    db.conn().execute("UPDATE jobs SET status='queued' WHERE status='resolving'")
    for row in db.q("SELECT * FROM jobs WHERE status IN ('running','cancelling')"):
        if row["box"]:
            leases.set_health(row["box"], "needs_attention", f"lab restarted during job {row['id']}: check the board, then clear")
        finish(row["id"], "error", error="lab service restarted during the job", keep_lease=True)
        p = json.loads(row.get("params") or "{}")
        if row["box"] and str(row.get("phase") or "").startswith("run-") and not p.get("experimental"):
            threading.Thread(target=reclaim, args=(row,), name=f"reclaim-{row['id']}", daemon=True).start()


def reclaim(row):
    """A job the restart orphaned keeps running on the board with nobody collecting it, and its work dir holds the
    tmpfs. Stop its script, undo bench_quiet and the rig binds, remove the dir; release the board only if dmesg shows
    no oops or BUG at all. Anything else (unreachable, an oops) stays held for a person."""
    jid, name = row["id"], row["box"]
    try:
        box = inventory.plugin(inventory.box(name), "transport")
        d = f"/tmp/sgxlab/{jid}"
        out = box.out(f"{reap_cmd(d)}for s in quiet rig; do [ -f {d}/$s.sh ] && sh {d}/$s.sh off {d}; done; "
                      f"rm -rf {d}; rmdir /tmp/sgxlab 2>/dev/null; echo @@ $(dmesg | grep -cE '{OOPS_RE}')", timeout=180)
        n = int(out.rsplit("@@", 1)[1])
        if "GPU lock still held" in out:
            db.event(f"job {jid}: the GPU lock is still held ({out.split('GPU lock still held by', 1)[1].splitlines()[0].strip()}); "
                     "board held", job_id=jid, box=name, level="warn")
            return
    except Exception as e:
        db.event(f"job {jid}: board not reclaimed after the restart ({e}); held", job_id=jid, box=name, level="warn")
        return
    if n:
        db.event(f"job {jid}: {n} oops/BUG line(s) in dmesg; board held", job_id=jid, box=name, level="warn")
        return
    leases.set_health(name, "ok", f"cleared: lab restart during job {jid}; its script stopped, work dir removed, no oops in dmesg")
    lease = leases.get(name)
    if lease and lease["job_id"] == jid:
        leases.release(name, jid)


def serve():
    recover()
    terminal.release_stale()
    for m in leases.migrate_mkdir_leases():
        print(f"mkdir-lock hold on {m['box']} is now lease {m['lease']} ({m['holder']})", flush=True)
    httpd.start()
    threading.Thread(target=poller.loop, name="poller", daemon=True).start()
    db.event("sgx-lab service started")
    while True:
        try:
            tick()
        except Exception:
            db.event(traceback.format_exc(), level="error")
        db.gh_set("service-heartbeat", time.time())
        time.sleep(5)
