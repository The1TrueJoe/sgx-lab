"""Per-box exclusive leases.

States: 'granted' (job may use the box), 'pending-legacy' (waiting for the legacy lock bridge to take the
board's old mkdir lock for us), 'external' (a session outside the lab holds the old lock).
A lease is released only by its holder, or by an explicit maintainer action. Health 'needs_attention'
blocks new leases until cleared.
"""
import time
from . import db, inventory
from .config import CFG


def _bridged(boxname):
    return CFG.get("bridge_legacy_locks") and inventory.box(boxname).get("legacy_lock")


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


def try_acquire(boxname, job_id, holder):
    """Returns the lease state for this job: 'granted', 'pending-legacy', or None (busy/blocked)."""
    with db.tx() as c:
        h = c.execute("SELECT health FROM boxes WHERE name=?", (boxname,)).fetchone()
        if h and h["health"] != "ok":
            return None
        cur = c.execute("SELECT * FROM leases WHERE box=?", (boxname,)).fetchone()
        if cur:
            if cur["state"] == "external" and cur["job_id"] is None and _bridged(boxname):
                # wait in line behind the session: the bridge puts us in the board's .queue file
                c.execute("UPDATE leases SET job_id=? WHERE box=?", (job_id, boxname))
                return "waiting"
            if cur["job_id"] == job_id:
                return "waiting" if cur["state"] == "external" else cur["state"]
            return None
        state = "pending-legacy" if _bridged(boxname) else "granted"
        c.execute("INSERT INTO leases(box, job_id, holder, state, since) VALUES (?,?,?,?,?)",
                  (boxname, job_id, holder, state, time.time()))
    db.event(f"lease {state} to job {job_id} ({holder})", job_id=job_id, box=boxname)
    return state


def unwait(job_id, keep=None):
    """Drop job_id's place in line on every board but `keep`."""
    db.conn().execute("UPDATE leases SET job_id=NULL WHERE state='external' AND job_id=? AND box!=?",
                      (job_id, keep or ""))


def release(boxname, job_id=None, force=False):
    with db.tx() as c:
        cur = c.execute("SELECT * FROM leases WHERE box=?", (boxname,)).fetchone()
        if not cur:
            return False
        if not force and job_id is not None and cur["job_id"] != job_id:
            return False
        if cur["state"] == "external":
            if cur["job_id"] == job_id:
                c.execute("UPDATE leases SET job_id=NULL WHERE box=?", (boxname,))
            elif force:
                c.execute("DELETE FROM leases WHERE box=?", (boxname,))
            return False
        if _bridged(boxname) and cur["state"] in ("granted", "pending-legacy"):
            # the bridge drops the Mac lock dir, then deletes this row
            c.execute("UPDATE leases SET state='releasing' WHERE box=?", (boxname,))
        else:
            c.execute("DELETE FROM leases WHERE box=?", (boxname,))
    db.event(f"lease released (job {job_id})", job_id=job_id, box=boxname)
    return True


def bridge_sync(mac_state):
    """Called by the Mac-side lock bridge with {lockname: {"held": bool, "owner": str, "ours": bool}}.
    Returns {"actions": [take/enqueue/release], "wanted": {lockname: [job ids that should be in its queue]}}."""
    actions, wanted = [], {}
    now = time.time()
    by_lock = {b.get("legacy_lock"): n for n, b in inventory.boxes().items() if b.get("legacy_lock")}
    for lock, boxname in by_lock.items():
        s = mac_state.get(lock)
        if s is None:
            continue
        legacy = s.get("owner") if s.get("held") and not s.get("ours") else None
        db.conn().execute("INSERT INTO boxes(name, legacy_owner, legacy_seen) VALUES (?,?,?) "
                          "ON CONFLICT(name) DO UPDATE SET legacy_owner=excluded.legacy_owner, "
                          "legacy_seen=excluded.legacy_seen", (boxname, legacy, now))
        if legacy:
            # last time a session outside the lab was using the board: the idle sample checks it
            db.conn().execute("UPDATE boxes SET legacy_busy=? WHERE name=?", (now, boxname))
        with db.tx() as c:
            cur = c.execute("SELECT * FROM leases WHERE box=?", (boxname,)).fetchone()
            cur = dict(cur) if cur else None
            if legacy:
                text = f"legacy: {legacy[:120]}"
                if cur is None:
                    c.execute("INSERT INTO leases(box, job_id, holder, state, since) VALUES (?,?,?,?,?)",
                              (boxname, None, text, "external", now))
                elif cur["state"] == "external":
                    c.execute("UPDATE leases SET holder=? WHERE box=?", (text, boxname))
                elif cur["state"] == "pending-legacy":
                    # a session got there first: back in line behind it
                    c.execute("UPDATE leases SET state='external', holder=? WHERE box=?", (text, boxname))
                elif cur["state"] == "releasing":
                    c.execute("DELETE FROM leases WHERE box=?", (boxname,))
                    cur = None
                if cur and cur["job_id"]:
                    wanted[lock] = [cur["job_id"]]
                    actions.append({"enqueue": boxname, "lock": lock, "job": cur["job_id"],
                                    "holder": f"sgx-lab job {cur['job_id']}"})
                continue
            if cur is None:
                if s.get("ours"):
                    actions.append({"release": boxname, "lock": lock})
                continue
            if cur["state"] == "external":
                if cur["job_id"]:
                    c.execute("UPDATE leases SET state='pending-legacy', holder=?, since=? WHERE box=?",
                              (f"sgx-lab job {cur['job_id']}", now, boxname))
                    cur["state"], cur["holder"] = "pending-legacy", f"sgx-lab job {cur['job_id']}"
                else:
                    c.execute("DELETE FROM leases WHERE box=?", (boxname,))
                    continue
            if cur["state"] == "pending-legacy":
                wanted[lock] = [cur["job_id"]]
                if s.get("ours"):
                    c.execute("UPDATE leases SET state='granted' WHERE box=?", (boxname,))
                else:
                    actions.append({"take": boxname, "lock": lock, "job": cur["job_id"], "holder": cur["holder"]})
            elif cur["state"] == "releasing":
                actions.append({"release": boxname, "lock": lock})
                if not s.get("ours"):
                    c.execute("DELETE FROM leases WHERE box=?", (boxname,))
            elif cur["state"] == "granted":
                wanted[lock] = [cur["job_id"]]
                en = c.execute("SELECT enrolled FROM boxes WHERE name=?", (boxname,)).fetchone()
                if s.get("ours") and not (en and en["enrolled"]):
                    actions.append({"enroll": boxname, "lock": lock})
                if not s.get("held"):
                    actions.append({"take": boxname, "lock": lock, "job": cur["job_id"], "holder": cur["holder"]})
                    db.event("legacy lock vanished under a granted lease; re-taking", box=boxname, level="warn")
    db.gh_set("bridge-last-sync", now)
    return {"actions": actions, "wanted": wanted, "locks": sorted(by_lock)}
