"""Data and actions behind the web GUI (lab/httpd.py routes them): login sessions, board cards, usage
timeline and stats, the job queue. Everything is derived from the jobs, leases and events tables."""
import hmac
import json
import re
import secrets as _rand
import threading
import time
from . import db, inventory, leases
from .config import CFG

SESSION_S = 12 * 3600
SESSIONS = {}
FAILS = {}
_lock = threading.Lock()
LEASE_START = re.compile(r"^lease (L\w+) to (.*) for (\d+) min")
LEASE_END = re.compile(r"^lease (L\w+) (?:released by|of) ")


# auth
def creds():
    """(user, password): the gui-password secret, else gui_password in lab.yaml, else admin/admin."""
    pw = None
    try:
        from . import secrets
        pw = secrets.get("gui-password")
    except Exception:
        pass
    return CFG.get("gui_user") or "admin", pw or CFG.get("gui_password") or "admin"


def login(user, password, ip):
    """A session token, or None. Five wrong tries from one address lock it out for a minute."""
    now = time.time()
    with _lock:
        n, until = FAILS.get(ip, (0, 0))
        if until > now:
            raise PermissionError("too many tries: wait a minute")
        u, p = creds()
        ok = hmac.compare_digest(str(user).encode(), u.encode()) & hmac.compare_digest(str(password).encode(), p.encode())
        if not ok:
            n += 1
            FAILS[ip] = (n, now + 60 if n >= 5 else 0)
            if n >= 5:
                FAILS[ip] = (0, now + 60)
            return None
        FAILS.pop(ip, None)
        for t in [t for t, s in SESSIONS.items() if s["exp"] < now]:
            del SESSIONS[t]
        tok = _rand.token_urlsafe(32)
        SESSIONS[tok] = {"user": u, "exp": now + SESSION_S, "ip": ip}
    return tok


def session(tok):
    s = SESSIONS.get(tok or "")
    if s and s["exp"] > time.time():
        return s
    SESSIONS.pop(tok or "", None)
    return None


def logout(tok):
    SESSIONS.pop(tok or "", None)


# boards
def boards():
    now = time.time()
    out = []
    for n, b in inventory.boxes().items():
        row = db.one("SELECT * FROM boxes WHERE name=?", n) or {}
        health = row.get("health") or "ok"
        lease = leases.get(n)
        job = None
        if lease and lease.get("job_id"):
            job = db.one("SELECT id, type, pr, phase, status, started FROM jobs WHERE id=?", lease["job_id"])
        status = ("needs_attention" if health != "ok" else
                  "running" if lease and lease.get("kind") == "job" else "leased" if lease else "idle")
        boot = db.one("SELECT ts, msg, job_id FROM events WHERE box=? AND msg LIKE 'test kernel up:%' "
                      "ORDER BY id DESC LIMIT 1", n)
        life = db.one("SELECT value FROM wear WHERE box=? AND metric='emmc_life' ORDER BY id DESC LIMIT 1", n)
        wr = db.q("SELECT job_id, metric, value FROM wear WHERE box=? AND metric LIKE 'bytes_written:%' "
                  "ORDER BY id DESC LIMIT 3", n)
        photo = b.get("photo")
        out.append({
            "name": n, "core": inventory.PUBLIC_CORE.get(b["core"], b["core"]), "soc": b["soc"], "status": status,
            "note": row.get("note") if health != "ok" else None, "ip": row.get("ip"),
            "lease": {"holder": lease["holder"], "kind": lease.get("kind"), "purpose": lease.get("purpose"),
                      "since": lease["since"], "expires_in_min": round((lease["expires"] - now) / 60) if lease.get("expires") else None}
            if lease else None,
            "job": job, "waiting": db.one("SELECT COUNT(*) AS n FROM waiters WHERE box=? AND (job_id IS NOT NULL OR seen>?)",
                                          n, now - leases.STALE_S)["n"],
            "last_boot": {"ts": boot["ts"], "job": boot["job_id"], "msg": boot["msg"][len("test kernel up: "):][:60]} if boot else None,
            "last_seen": row.get("last_seen"), "emmc_life": json.loads(life["value"]) if life else None,
            "written": [{"job": x["job_id"], "part": x["metric"].split(":", 1)[1], "bytes": int(json.loads(x["value"]))} for x in wr],
            "photo": photo if photo and re.match(r"^[\w.-]+\.(jpe?g|png|webp)$", photo) else None})
    return out


# usage
def _clip(bins, t0, s, e):
    """Add [s, e) to the day bins starting at t0 (86400 s each)."""
    for i in range(len(bins)):
        a, z = t0 + i * 86400, t0 + (i + 1) * 86400
        if e > a and s < z:
            bins[i] += min(e, z) - max(s, a)


def _lease_spans(now, since):
    """Interactive lease spans [(box, start, end, holder, lease id)] from the event log (the lease row is
    deleted on release): start and end events paired by lease id; one still held ends now, one that was never
    closed (a restart) ends at its first ttl."""
    ev = db.q("SELECT ts, box, msg FROM events WHERE msg GLOB 'lease L*' AND ts>? ORDER BY id", since - 86400)
    live = {r["lease_id"] for r in db.q("SELECT lease_id FROM leases WHERE kind='interactive'")}
    spans, ends = {}, {}
    for e in ev:
        m = LEASE_START.match(e["msg"])
        if m:
            spans[m.group(1)] = [e["box"], e["ts"], None, m.group(2), int(m.group(3)) * 60]
            continue
        m = LEASE_END.match(e["msg"])
        if m:
            ends[m.group(1)] = e["ts"]
    out = []
    for lid, (box, s, _, holder, ttl) in spans.items():
        end = ends.get(lid) or (now if lid in live else min(now, s + ttl))
        out.append((box, s, max(end, s), holder, lid))
    return out


def usage(days=14):
    days = max(1, min(int(days), 60))
    now = time.time()
    today = now - now % 86400
    t0 = today - (days - 1) * 86400
    day_s = [min(86400, max(0, now - (t0 + i * 86400))) for i in range(days)]
    names = list(inventory.boxes())
    jobs = db.q("SELECT id, type, box, pr, status, created, started, finished FROM jobs WHERE started IS NOT NULL "
                "AND box IS NOT NULL AND COALESCE(finished, ?) > ? ORDER BY id", now, t0)
    spans = [s for s in _lease_spans(now, t0) if s[2] > t0]
    out = {"t0": t0, "now": now, "days": [time.strftime("%Y-%m-%d", time.gmtime(t0 + i * 86400)) for i in range(days)],
           "elapsed": day_s, "boards": {}}
    for n in names:
        jb, lb = [0.0] * days, [0.0] * days
        nj, wait = [0] * days, [[] for _ in range(days)]
        segs = []
        for j in jobs:
            if j["box"] != n:
                continue
            e = j["finished"] or now
            _clip(jb, t0, j["started"], e)
            segs.append({"kind": "job", "start": j["started"], "end": e, "label": f"job {j['id']} {j['type']}"
                         + (f" PR {j['pr']}" if j["pr"] else "")})
            i = int((j["started"] - t0) // 86400)
            if 0 <= i < days:
                nj[i] += 1
                wait[i].append(max(0, j["started"] - j["created"]))
        for box, s, e, holder, _lid in spans:
            if box == n:
                _clip(lb, t0, s, e)
                segs.append({"kind": "lease", "start": s, "end": e, "label": holder})
        daily = []
        for i in range(days):
            busy = min(day_s[i], jb[i] + lb[i])
            daily.append({"jobs": round(jb[i]), "leases": round(lb[i]), "idle": round(max(0, day_s[i] - busy)),
                          "n_jobs": nj[i], "busy_pct": round(100 * busy / day_s[i], 1) if day_s[i] else 0.0,
                          "wait": round(sum(wait[i]) / len(wait[i])) if wait[i] else None})
        out["boards"][n] = {"daily": daily, "segments": [s for s in segs if s["end"] > t0],
                            "stats": _stats(daily, day_s, wait)}
    return out


def _stats(daily, day_s, wait):
    def pct(k):
        el = sum(day_s[-k:])
        return round(100 * sum(d["jobs"] + d["leases"] for d in daily[-k:]) / el, 1) if el else 0.0
    w7 = [x for ws in wait[-7:] for x in ws]
    wall = [x for ws in wait for x in ws]
    return {"busy_today_pct": pct(1), "busy_7d_pct": pct(7), "busy_window_pct": pct(len(daily)),
            "jobs_per_day_7d": round(sum(d["n_jobs"] for d in daily[-7:]) / min(7, len(daily)), 1),
            "jobs_per_day_window": round(sum(d["n_jobs"] for d in daily) / len(daily), 1),
            "mean_wait_7d_s": round(sum(w7) / len(w7)) if w7 else None,
            "mean_wait_window_s": round(sum(wall) / len(wall)) if wall else None}


# jobs
def _job(r):
    res = json.loads(r["result"]) if r.get("result") else {}
    return {"id": r["id"], "type": r["type"], "core": r["core"], "box": r["box"], "status": r["status"],
            "phase": r["phase"], "pr": r["pr"], "pr_url": f"https://github.com/{CFG['repo']}/pull/{r['pr']}" if r["pr"] else None,
            "sha": (r["sha"] or "")[:8], "requester": r["requester"], "created": r["created"], "started": r["started"],
            "finished": r["finished"], "error": r["error"],
            "verdict": res.get("verdict") if isinstance(res, dict) else None,
            "perf": res.get("perf") if isinstance(res, dict) else None}


def jobs(recent=40):
    from . import service
    cols = "id, type, core, box, status, phase, pr, sha, requester, created, started, finished, error, result"
    act = db.q(f"SELECT {cols} FROM jobs WHERE status IN ({','.join('?' * len(service.ACTIVE))}) ORDER BY id DESC",
               *service.ACTIVE)
    old = db.q(f"SELECT {cols} FROM jobs WHERE status NOT IN ({','.join('?' * len(service.ACTIVE))}) "
               "ORDER BY id DESC LIMIT ?", *service.ACTIVE, max(1, min(int(recent), 200)))
    return {"active": [_job(r) for r in act], "recent": [_job(r) for r in old]}


def job(jid):
    r = db.one("SELECT * FROM jobs WHERE id=?", int(jid))
    if not r:
        raise KeyError(f"no job {jid}")
    d = _job(r)
    d["events"] = list(reversed(db.q("SELECT ts, level, msg FROM events WHERE job_id=? ORDER BY id DESC LIMIT 40", int(jid))))
    return d


def cancel(jid, who):
    from . import mcp
    r = mcp.cancel_job(int(jid))          # the code path of `sgx-lab cancel`
    db.event(f"cancel requested from the web GUI by {who}: {r.get('status') or r.get('note')}", job_id=int(jid))
    return r
