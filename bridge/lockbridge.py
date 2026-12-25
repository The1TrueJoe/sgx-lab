#!/usr/bin/env python3
"""Legacy lock bridge: for sites where people or agents already share boards through a directory of mkdir
locks (<name>.lock dirs with an owner file, optional <name>.queue files), on a machine the lab host cannot
see. It mirrors those locks into lab leases so the lab and the old users never hold a board at once.
Which lock belongs to which board is the inventory's legacy_lock; the lab tells the bridge the names.

Every 15 s: report which old locks are held (and whether by the lab), get actions back, carry them out:
- take: put a line in <box>.queue and mkdir <box>.lock only when that line is the first waiting one
  (the README rule), then write an owner file naming the lab job.
- enqueue: the lock is someone else's: just make sure the lab's line is in the queue.
- release: remove the lock dir (only if its owner is the lab) and the lab's queue lines.
Never breaks a lock that is not the lab's.
Env: SGXLAB_LOCKS (the lock dir), SGXLAB_SSH (user@lab-host), SGXLAB_APP (/srv/sgx-lab/app).
Run: lockbridge.py [--once]
"""
import json
import os
import subprocess
import sys
import time

LOCKS = os.path.expanduser(os.environ.get("SGXLAB_LOCKS", ""))
LAB = os.environ.get("SGXLAB_SSH", "")
CMD = os.environ.get("SGXLAB_APP", "/srv/sgx-lab/app") + "/bin/sgx-lab bridge-sync"
NAMES = []
TAG = "sgx-lab job"


def owner(lock):
    try:
        return open(os.path.join(LOCKS, lock, "owner")).read().strip()
    except OSError:
        return "(no owner file)"


def state():
    st = {}
    for n in NAMES:
        held = os.path.isdir(os.path.join(LOCKS, n))
        o = owner(n) if held else None
        st[n] = {"held": held, "owner": o, "ours": bool(held and o.startswith(TAG))}
    return st


def qpath(lock):
    return os.path.join(LOCKS, lock.replace(".lock", ".queue"))


def qlines(lock):
    p = qpath(lock)
    return open(p).read().splitlines() if os.path.exists(p) else None


def ensure_line(lock, job, holder):
    lines = qlines(lock)
    if lines is None:
        return True                     # no queue file for this box: first come, first served
    mine = f"{TAG} {job}:"
    if not any(l.startswith(mine) for l in lines):
        with open(qpath(lock), "a") as f:
            f.write(f"{mine} {holder} (lab lease; ask through the sgx-lab MCP), queued {time.strftime('%H:%MZ', time.gmtime())}\n")
        lines = qlines(lock)
    waiting = [l for l in lines[1:] if l.strip()]
    return bool(waiting) and waiting[0].startswith(mine)


def drop_lines(lock):
    lines = qlines(lock)
    if lines is None:
        return
    keep = [lines[0]] + [l for l in lines[1:] if not l.startswith(TAG)] if lines else []
    with open(qpath(lock), "w") as f:
        f.write("\n".join(keep) + "\n")


def prune(lock, keep):
    """Remove the lab's lines for jobs that no longer wait for this board."""
    lines = qlines(lock)
    if not lines:
        return
    new = [lines[0]] + [l for l in lines[1:]
                        if not l.startswith(TAG) or any(l.startswith(f"{TAG} {j}:") for j in keep)]
    if new != lines:
        with open(qpath(lock), "w") as f:
            f.write("\n".join(new) + "\n")


def act(a):
    lock = a.get("lock")
    if "enqueue" in a:
        ensure_line(lock, a["job"], a["holder"])
    elif "take" in a:
        if ensure_line(lock, a["job"], a["holder"]):
            try:
                os.mkdir(os.path.join(LOCKS, lock))
            except FileExistsError:
                return
            with open(os.path.join(LOCKS, lock, "owner"), "w") as f:
                f.write(f"{TAG} {a['job']} ({a['holder']}) via sgx-lab lease since {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n")
    elif "enroll" in a:
        if owner(lock).startswith(TAG):
            here = os.path.dirname(os.path.abspath(__file__))
            r = subprocess.run(["sh", os.path.join(here, "enroll.sh"), a["enroll"], lock], capture_output=True,
                               text=True, timeout=120)
            print(time.strftime("%H:%M:%S"), "enroll", a["enroll"], r.returncode, (r.stdout + r.stderr).strip()[-200:], flush=True)
    elif "release" in a:
        if owner(lock).startswith(TAG):
            try:
                os.unlink(os.path.join(LOCKS, lock, "owner"))
            except OSError:
                pass
            os.rmdir(os.path.join(LOCKS, lock))
        drop_lines(lock)


def call(st):
    p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", LAB, CMD], input=json.dumps(st),
                       capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        print(time.strftime("%H:%M:%S"), "lab unreachable:", p.stderr.strip()[-200:], file=sys.stderr)
        return None
    reply = json.loads(p.stdout or "{}")
    NAMES[:] = reply.get("locks", NAMES)
    return reply


def sync():
    if not NAMES and call({}) is None:
        return
    reply = call(state())
    if reply is None:
        return
    actions = reply.get("actions", [])
    for a in actions:
        act(a)
    for lock in NAMES:
        prune(lock, reply.get("wanted", {}).get(lock, []))
    if actions:
        print(time.strftime("%H:%M:%S"), json.dumps(actions), flush=True)
        call(state())


if __name__ == "__main__":
    if not (LOCKS and LAB):
        sys.exit("set SGXLAB_LOCKS and SGXLAB_SSH")
    once = "--once" in sys.argv
    while True:
        try:
            sync()
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "bridge error:", e, file=sys.stderr, flush=True)
        if once:
            break
        time.sleep(15)
