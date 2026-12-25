"""Per-board exclusive leases, and one first-come queue per board shared by lab jobs and sessions.

A lease is kind 'job' (a lab job; released when the job ends) or 'interactive' (a session, through the MCP
or `sgx-lab lease`): it expires at `expires` unless renewed, so a dead session cannot keep a board. A board
in needs_attention stays held: its lease never expires and nothing new is granted until a human clears it.
An interactive waiter keeps its place in line only while it keeps asking (STALE_S between calls).
"""
import secrets
import time
from . import db, inventory

STALE_S = 150
MAX_TTL_MIN = 12 * 60


def get(boxname):
    return db.one("SELECT * FROM leases WHERE box=?", boxname)


def health(boxname):
    r = db.one("SELECT health, note FROM boxes WHERE name=?", boxname)
    return (r["health"], r["note"]) if r else ("ok", None)


def set_health(boxname, h, note=None):
    db.conn().execute("INSERT INTO boxes(name, health, note) VALUES (?,?,?) "
                      "ON CONFLICT(name) DO UPDATE SET health=excluded.health, note=excluded.note",
                      (boxname, h, note))
    db.event(f"health -> {h}: {note or ''}", box=boxname, level="warn" if h != "ok" else "info")


def _busy(c, boxname, now):
    # a session used the board just now: the next job's idle write sample is flagged (jobs/base.py)
    c.execute("INSERT INTO boxes(name, legacy_busy) VALUES (?,?) ON CONFLICT(name) DO UPDATE SET "
              "legacy_busy=excluded.legacy_busy", (boxname, now))


def _ok(c, boxname):
    h = c.execute("SELECT health FROM boxes WHERE name=?", (boxname,)).fetchone()
    return not h or h["health"] == "ok"


def _line(c, boxname, now):
    """The board's waiters, oldest first, after dropping interactive ones that stopped asking and jobs
    that no longer wait."""
    c.execute("DELETE FROM waiters WHERE box=? AND job_id IS NULL AND seen<?", (boxname, now - STALE_S))
    c.execute("DELETE FROM waiters WHERE box=? AND job_id IS NOT NULL AND job_id NOT IN "
              "(SELECT id FROM jobs WHERE status='waiting-box')", (boxname,))
    return [dict(r) for r in c.execute("SELECT * FROM waiters WHERE box=? ORDER BY id", (boxname,))]


def _desc(lease, now):
    if not lease:
        return None
    d = {k: lease[k] for k in ("holder", "kind", "purpose", "job_id") if lease.get(k) is not None}
    d["since"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(lease["since"]))
    if lease.get("expires"):
        d["expires_in_min"] = round((lease["expires"] - now) / 60, 1)
    return d


# lab jobs
def try_acquire(boxname, job_id, holder):
    """'granted', or 'waiting' (in line behind a lease or earlier waiters, or the board is held)."""
    now = time.time()
    with db.tx() as c:
        cur = c.execute("SELECT * FROM leases WHERE box=?", (boxname,)).fetchone()
        if cur and cur["job_id"] == job_id:
            return "granted"
        if not c.execute("SELECT 1 FROM waiters WHERE box=? AND job_id=?", (boxname, job_id)).fetchone():
            c.execute("INSERT INTO waiters(box, job_id, holder, since, seen) VALUES (?,?,?,?,?)",
                      (boxname, job_id, holder, now, now))
        line = _line(c, boxname, now)
        if cur or not _ok(c, boxname) or line[0]["job_id"] != job_id:
            return "waiting"
        c.execute("INSERT INTO leases(box, job_id, holder, state, since, kind) VALUES (?,?,?,?,?,?)",
                  (boxname, job_id, holder, "granted", now, "job"))
        c.execute("DELETE FROM waiters WHERE job_id=?", (job_id,))
    db.event(f"lease granted to job {job_id} ({holder})", job_id=job_id, box=boxname)
    return "granted"


def unwait(job_id, keep=None):
    db.conn().execute("DELETE FROM waiters WHERE job_id=?", (job_id,))


def release(boxname, job_id=None, force=False):
    """A job's lease (or any lease with force, for a maintainer)."""
    with db.tx() as c:
        cur = c.execute("SELECT * FROM leases WHERE box=?", (boxname,)).fetchone()
        if not cur or (not force and job_id is not None and cur["job_id"] != job_id):
            return False
        c.execute("DELETE FROM leases WHERE box=?", (boxname,))
        if cur["kind"] == "interactive":
            _busy(c, boxname, time.time())
    db.event(f"lease released ({'job ' + str(job_id) if job_id else cur['holder']})", job_id=job_id, box=boxname)
    return True


# sessions
def acquire(boxname, holder, purpose="", ttl_min=60, wait_s=0):
    """Take a board for a session. Returns the lease, or who holds it and the caller's place in line."""
    inventory.box(boxname)
    holder, purpose = str(holder or "").strip()[:120], str(purpose or "").strip()[:200]
    if not holder:
        raise ValueError("holder: name the session (its title), so others know whom to ask")
    ttl = max(5, min(int(ttl_min or 60), MAX_TTL_MIN))
    deadline = time.time() + max(0, min(int(wait_s or 0), 600))
    while True:
        now = time.time()
        with db.tx() as c:
            cur = c.execute("SELECT * FROM leases WHERE box=?", (boxname,)).fetchone()
            if cur and cur["kind"] == "interactive" and cur["holder"] == holder:
                return {"granted": True, "lease": cur["lease_id"], "box": boxname, "note": "already yours",
                        "expires_in_min": round((cur["expires"] - now) / 60, 1)}
            w = c.execute("SELECT id FROM waiters WHERE box=? AND job_id IS NULL AND holder=?",
                          (boxname, holder)).fetchone()
            if w:
                c.execute("UPDATE waiters SET seen=?, purpose=?, ttl=? WHERE id=?", (now, purpose, ttl, w["id"]))
            else:
                c.execute("INSERT INTO waiters(box, holder, purpose, ttl, since, seen) VALUES (?,?,?,?,?,?)",
                          (boxname, holder, purpose, ttl, now, now))
            line = _line(c, boxname, now)
            pos = next(i for i, x in enumerate(line) if x["job_id"] is None and x["holder"] == holder)
            ok = _ok(c, boxname)
            if not cur and ok and pos == 0:
                lid = "L" + secrets.token_hex(6)
                c.execute("INSERT INTO leases(box, job_id, holder, state, since, kind, lease_id, purpose, expires, ttl) "
                          "VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (boxname, None, holder, "granted", now, "interactive", lid, purpose, now + ttl * 60, ttl))
                c.execute("DELETE FROM waiters WHERE box=? AND job_id IS NULL AND holder=?", (boxname, holder))
                _busy(c, boxname, now)
                granted = {"granted": True, "lease": lid, "box": boxname, "expires_in_min": ttl}
            else:
                granted = None
                busy = {"granted": False, "box": boxname, "held_by": _desc(dict(cur) if cur else None, now),
                        "health": None if ok else health(boxname), "place_in_line": pos + 1,
                        "ahead": [x["holder"] for x in line[:pos]],
                        "note": f"ask again within {STALE_S} s to keep your place"}
        if granted:
            db.event(f"lease {granted['lease']} to {holder} for {ttl} min: {purpose}", box=boxname)
            return granted
        if time.time() >= deadline:
            return busy
        time.sleep(2)


def _mine(c, lease_id):
    cur = c.execute("SELECT * FROM leases WHERE lease_id=?", (str(lease_id),)).fetchone()
    if not cur:
        raise ValueError(f"no lease {lease_id}: it expired or was released; acquire the board again")
    return dict(cur)


def renew(lease_id, ttl_min=None):
    now = time.time()
    with db.tx() as c:
        cur = _mine(c, lease_id)
        ttl = max(5, min(int(ttl_min or cur["ttl"] or 60), MAX_TTL_MIN))
        c.execute("UPDATE leases SET expires=?, ttl=? WHERE lease_id=?", (now + ttl * 60, ttl, cur["lease_id"]))
        _busy(c, cur["box"], now)
    return {"lease": cur["lease_id"], "box": cur["box"], "expires_in_min": ttl}


def release_lease(lease_id, attention=None):
    """Give the board back; with attention (an oops, a wedge, a board that will not come back), mark it
    needs_attention instead: it stays held until a human clears it."""
    with db.tx() as c:
        cur = _mine(c, lease_id)
        if not attention:
            c.execute("DELETE FROM leases WHERE lease_id=?", (cur["lease_id"],))
        _busy(c, cur["box"], time.time())
    if attention:
        set_health(cur["box"], "needs_attention", f"{cur['holder']}: {attention}")
        return {"released": False, "box": cur["box"], "held": "needs_attention until a human clears it"}
    db.event(f"lease {cur['lease_id']} released by {cur['holder']}", box=cur["box"])
    return {"released": True, "box": cur["box"]}


def mine(holder=None):
    now = time.time()
    q = "SELECT * FROM leases WHERE kind='interactive'" + (" AND holder=?" if holder else "")
    out = [dict(_desc(dict(r), now), box=r["box"], lease=r["lease_id"]) for r in db.q(q, *([holder] if holder else []))]
    wq = "SELECT box, holder, since FROM waiters WHERE job_id IS NULL" + (" AND holder=?" if holder else "")
    return {"leases": out, "waiting": db.q(wq, *([holder] if holder else []))}


def show(lease_id):
    now = time.time()
    with db.tx() as c:
        cur = _mine(c, lease_id)
    return dict(_desc(cur, now), box=cur["box"], lease=cur["lease_id"])


def line(boxname):
    with db.tx() as c:
        return [x["holder"] for x in _line(c, boxname, time.time())]


def expire():
    """Called by the service: drop interactive leases past their time, unless the board needs attention."""
    now = time.time()
    gone = []
    with db.tx() as c:
        for r in c.execute("SELECT * FROM leases WHERE kind='interactive' AND expires<?", (now,)).fetchall():
            if _ok(c, r["box"]):
                c.execute("DELETE FROM leases WHERE box=?", (r["box"],))
                _busy(c, r["box"], now)
                gone.append(dict(r))
    for r in gone:
        db.event(f"lease {r['lease_id']} of {r['holder']} expired (not renewed)", box=r["box"], level="warn")
    return gone


def migrate_mkdir_leases(hours=24):
    """Once, after the mkdir-lock bridge: a board a session held through its old lock becomes an
    interactive lease that session can take over (renew) or release."""
    now = time.time()
    out = []
    with db.tx() as c:
        c.execute("DELETE FROM leases WHERE state IN ('pending-legacy', 'releasing') "
                  "OR (state='granted' AND kind='job' AND job_id NOT IN (SELECT id FROM jobs WHERE status='running'))")
        for r in c.execute("SELECT * FROM leases WHERE state='external'").fetchall():
            lid = "L" + secrets.token_hex(6)
            holder = (r["holder"] or "").replace("legacy: ", "", 1)[:120]
            c.execute("UPDATE leases SET state='granted', kind='interactive', job_id=NULL, holder=?, lease_id=?, "
                      "purpose=?, expires=?, ttl=? WHERE box=?",
                      (holder, lid, "held through the old mkdir lock", now + hours * 3600, 60, r["box"]))
            out.append({"box": r["box"], "lease": lid, "holder": holder})
        c.execute("DELETE FROM waiters")
    for x in out:
        db.event(f"mkdir-lock hold on {x['box']} -> lease {x['lease']} ({x['holder']}), {hours} h", box=x["box"])
    return out
