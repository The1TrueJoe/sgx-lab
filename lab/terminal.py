"""Web terminal: a pty running ssh to a board (or a shell on the lab host), bridged to a WebSocket.

A board terminal takes a normal interactive lease first (so it never collides with a job) and gives it back on
close. A board marked needs_attention opens only with an explicit confirm; the board is already held, so no
new lease is taken, and a board whose job is still running never opens.
Client frames: binary = keystrokes; text = JSON {"resize": [cols, rows]}.
Server frames: binary = terminal output; text = JSON {"type": ready|busy|confirm|error|exit, ...}."""
import fcntl
import json
import os
import secrets
import signal
import socket
import struct
import subprocess
import sys
import termios
import threading
import time
from . import db, inventory, leases
from .ws import BINARY, TEXT, Closed

MAX_SESSIONS = 4
TTL_MIN = 30
RENEW_S = 300
HOLDER = "web terminal"
_active = set()
_lock = threading.Lock()
# child: take the pty as controlling terminal (so job control and ssh -tt work), then exec the command
_CHILD = "import os,sys,fcntl,termios\nfcntl.ioctl(0,termios.TIOCSCTTY,0)\nos.execvpe(sys.argv[1],sys.argv[1:],os.environ)"


def _msg(ws, **kw):
    ws.send(TEXT, json.dumps(kw))


def _winsize(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(1, min(rows, 500)), max(1, min(cols, 500)), 0, 0))


def board_argv(name):
    t = inventory.plugin(inventory.box(name), "transport")
    if not hasattr(t, "argv"):
        raise ValueError(f"{name}: its transport plugin has no interactive login")
    a = t.argv("true")[:-1]          # ssh -i key opts user@addr, without the command
    return [a[0], "-tt"] + a[1:]


def _claim(ws, name, confirm, who):
    """The lease id (or None while a needs_attention hold is the exclusion), or a message dict to refuse."""
    health, note = leases.health(name)
    cur = leases.get(name)
    if health != "ok":
        if cur and cur.get("job_id"):
            j = db.one("SELECT status FROM jobs WHERE id=?", cur["job_id"])
            if j and j["status"] in ("running", "cancelling"):
                return {"type": "error", "error": f"{name} is running job {cur['job_id']}: cancel it first"}
        if not confirm:
            return {"type": "confirm", "box": name, "note": note or "",
                    "message": f"{name} is marked needs_attention. Open a terminal anyway?"}
        db.event(f"web terminal on needs_attention board confirmed by {who}", box=name, level="warn")
        return {"lease": None}
    holder = f"{HOLDER} {who} #{secrets.token_hex(2)}"
    r = leases.acquire(name, holder, "web terminal", TTL_MIN, 0)
    if not r.get("granted"):
        # a refused ask must not keep a place in the board's line (it would hold up jobs)
        db.conn().execute("DELETE FROM waiters WHERE box=? AND job_id IS NULL AND holder=?", (name, holder))
        h = r.get("held_by") or {}
        why = h.get("holder") or (f"health {r['health'][0]}" if r.get("health") else "others first in line")
        return {"type": "busy", "box": name, "held_by": why, "purpose": h.get("purpose"),
                "message": f"{name} is held by {why}. Try again when it is free."}
    return {"lease": r["lease"]}


def run(ws, target, who, confirm=False, cols=100, rows=30):
    with _lock:
        if len(_active) >= MAX_SESSIONS:
            _msg(ws, type="error", error=f"{MAX_SESSIONS} terminals are already open")
            return
        _active.add(ws)
    lease_id, proc, master, pt, t0 = None, None, None, None, time.time()
    try:
        if target == "lab":
            argv, box = ["/bin/bash", "-l"], None
        else:
            box = target
            argv = board_argv(box)          # KeyError for an unknown board, BoxGone if it is not on the network
            c = _claim(ws, box, confirm, who)
            if "type" in c:
                _msg(ws, **c)
                return
            lease_id = c["lease"]
        db.event(f"web terminal opened on {target} by {who}", box=box)
        master, slave = os.openpty()
        _winsize(master, cols, rows)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.expanduser("~"),
               "TERM": "xterm-256color", "LANG": "C.UTF-8"}
        proc = subprocess.Popen([sys.executable, "-c", _CHILD] + argv, stdin=slave, stdout=slave, stderr=slave,
                                start_new_session=True, close_fds=True, env=env)
        os.close(slave)
        _msg(ws, type="ready", target=target, lease=lease_id)
        stop = threading.Event()

        def pump():
            try:
                while True:
                    d = os.read(master, 65536)
                    if not d:
                        break
                    ws.send(BINARY, d)
            except (OSError, Closed):
                pass
            stop.set()
            try:
                _msg(ws, type="exit", code=proc.wait(timeout=3))
            except (Closed, subprocess.TimeoutExpired):
                pass
            ws.close()
            try:
                ws.sock.shutdown(socket.SHUT_RD)     # wake the reader below
            except OSError:
                pass

        def renew():
            while not stop.wait(RENEW_S):
                try:
                    leases.renew(lease_id, TTL_MIN)
                except ValueError:
                    _msg(ws, type="error", error="the board lease was lost: closing")
                    ws.close()
                    return

        pt = threading.Thread(target=pump, name="term-out", daemon=True)
        pt.start()
        if lease_id:
            threading.Thread(target=renew, name="term-renew", daemon=True).start()
        while True:
            m = ws.recv()
            if m is None:
                break
            op, data = m
            if op == BINARY:
                os.write(master, data)
            else:
                try:
                    c, r = json.loads(data)["resize"]
                    _winsize(master, int(c), int(r))
                except (ValueError, KeyError, TypeError):
                    pass
        stop.set()
    except KeyError as e:
        _msg(ws, type="error", error=str(e.args[0]))
    except Exception as e:                   # a board off the network, a closed socket
        try:
            _msg(ws, type="error", error=f"{type(e).__name__}: {e}")
        except Closed:
            pass
    finally:
        if proc:
            try:
                os.killpg(proc.pid, signal.SIGHUP)
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
        if pt:
            pt.join(3)
        if master is not None:
            os.close(master)
        if lease_id:
            try:
                leases.release_lease(lease_id)
            except ValueError:
                pass
        if proc:
            db.event(f"web terminal on {target} closed after {int(time.time() - t0)} s", box=None if target == "lab" else target)
        with _lock:
            _active.discard(ws)


def release_stale():
    """After a service restart the terminals are gone: give back the leases they held."""
    for r in db.q("SELECT lease_id FROM leases WHERE kind='interactive' AND holder LIKE ?", HOLDER + " %"):
        try:
            leases.release_lease(r["lease_id"])
        except ValueError:
            pass
