"""Job harness: per-job directory on the lab host, board-side tmpfs work dir, detached run, polling,
log streaming, and the policies the core enforces whatever a plugin does:

- oops means stop: a new oops/BUG in dmesg stops the run and holds the board (no forced reboot, no sysrq);
- flash budget: writes to the board's storage device during the job, plus what plugins charge for their
  own writes, may not pass the board plugin's flash_budget_bytes; past it the run stops and the board is held;
- host pauses (the lab host is a VM that may be saved at any time) extend deadlines and never drop a lease.
"""
import json
import os
import re
import shlex
import tarfile
import time
import traceback
from .. import db, inventory, leases
from ..clock import Deadline
from ..config import APP, CFG
from ..kitserver import KitServer
from ..plugins.sources import safe_extract_tar
from ..plugins.transport import BoxGone, NotEnrolled

BOXSCRIPTS = os.path.join(APP, "lab", "box")
# The kernel's own markers only. A bare "Call trace:" is also the OOM killer's dump_stack, not an oops.
OOPS_RE = "Oops|BUG:|Unable to handle|Kernel panic|WARNING:.*powervr_sgx"
OOM_RE = "invoked oom-killer|Out of memory:|oom-kill:"


class JobFailed(Exception):
    pass


class Wedged(Exception):
    pass


class FlashBudget(Exception):
    pass


class Cancelled(Exception):
    pass


class OutOfMemory(Exception):
    pass


def count_matches(text, pattern):
    """Lines of dmesg text the board's `grep -E pattern` would count."""
    return sum(1 for l in text.splitlines() if re.search(pattern, l))


def jobdir(job_id):
    d = os.path.join(CFG["jobs_dir"], str(job_id))
    os.makedirs(d, exist_ok=True)
    return d


def reap_cmd(bdir):
    """reap.sh run from the lab's copy, so it works on a dir whose scripts are gone (a restart's orphan)."""
    with open(os.path.join(BOXSCRIPTS, "reap.sh")) as f:
        return f"sh -s {bdir} << 'REAP_EOF'\n{f.read()}REAP_EOF\n"


def parse_diskstats(text):
    """{device: (sectors_read, sectors_written, writes_completed)} from /proc/diskstats."""
    out = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 10:
            try:
                out[f[2]] = (int(f[5]), int(f[9]), int(f[7]))
            except ValueError:
                pass
    return out


class Job:
    kind = "base"

    def __init__(self, row, b):
        self.row = row
        self.id = row["id"]
        self.params = json.loads(row["params"] or "{}")
        self.b = b
        self.box = inventory.plugin(b, "transport")
        self.bp = inventory.plugin(b, "board")
        self.dev = b["storage"].get("device")
        self.budget = self.bp.flash_budget_bytes
        self.charged = 0
        self.rig = []
        self.quiet_wanted, self.quiet_env, self.quiet_state, self.touched = False, {}, {"mode": "off"}, False
        self.dir = jobdir(self.id)
        self.bdir = f"/tmp/sgxlab/{self.id}"
        self.logf = open(os.path.join(self.dir, "lab.log"), "a", buffering=1)
        self.result = {}
        self.wear = {}
        self.s0 = None
        bl = self.params.get("builds") or self.params.get("kits") or {}
        self.builds = {k: dict(v, tgz=os.path.join(self.dir, f"kit-{k}.tgz")) for k, v in bl.items()} or None

    # bookkeeping
    def log(self, msg, level="info"):
        self.logf.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}\n")
        db.event(msg, job_id=self.id, box=self.b["name"], level=level)

    def phase(self, p):
        db.conn().execute("UPDATE jobs SET phase=? WHERE id=?", (p, self.id))
        self.log(f"phase: {p}")

    def check_cancel(self):
        r = db.one("SELECT status FROM jobs WHERE id=?", self.id)
        if r and r["status"] == "cancelling":
            raise Cancelled("cancelled")

    def max_secs(self, default_hours=None):
        return int(self.b["policy"].get("max_job_hours", default_hours or 6) * 3600)

    # flash budget
    def charge(self, nbytes, what):
        """A plugin calls this before it writes flash on purpose. Refuses past the budget."""
        if self.charged + nbytes > self.budget:
            raise FlashBudget(f"{what}: {nbytes} B would pass the flash budget ({self.charged}/{self.budget} B used)")
        self.charged += nbytes
        db.wear(self.b["name"], f"charged:{what}", nbytes, self.id)

    def dev_written(self, ds_a, ds_b):
        if not self.dev or self.dev not in ds_b:
            return None
        return (ds_b[self.dev][1] - ds_a.get(self.dev, (0, 0, 0))[1]) * 512

    # board side
    def snapshot(self, tag):
        """dmesg + diskstats + eMMC life fields, saved under the job dir. Read-only on the board."""
        dev = self.dev or ""
        life = (f"for f in life_time pre_eol_info; do echo $f=$(cat /sys/block/{dev}/device/$f 2>/dev/null); done; "
                if dev.startswith("mmc") else "")
        out = self.box.out(f"cat /proc/diskstats 2>/dev/null; echo '@@'; uname -r; cat /proc/cmdline; echo '@@'; "
                           f"{life}cat /proc/uptime", timeout=60)
        parts = out.split("@@\n")
        mid = parts[1].splitlines() if len(parts) > 1 else []
        tail = parts[2].strip().splitlines() if len(parts) > 2 else ["0"]
        snap = {"t": time.time(), "diskstats": parse_diskstats(parts[0]),
                "uname": mid[0] if mid else "", "cmdline": mid[1] if len(mid) > 1 else "",
                "extra": "\n".join(tail[:-1]), "uptime": float(tail[-1].split()[0])}
        with open(os.path.join(self.dir, f"dmesg-{tag}.txt"), "w") as f:
            f.write(self.box.run("dmesg", timeout=60).stdout)
        with open(os.path.join(self.dir, f"snap-{tag}.json"), "w") as f:
            json.dump(snap, f, indent=1)
        return snap

    def written(self, a, b):
        """Bytes written per partition of the storage device between snapshots a and b (same boot)."""
        res = {}
        for name, (r1, w1, n1) in b["diskstats"].items():
            if self.dev and not name.startswith(self.dev):
                continue
            r0, w0, n0 = a["diskstats"].get(name, (0, 0, 0))
            if w1 - w0 or name == self.dev:
                res[name] = {"bytes_written": (w1 - w0) * 512, "writes": n1 - n0}
        return res

    def last_busy(self):
        """When the board last finished other work: a lab job, or a session's lease (boxes.legacy_busy)."""
        r = db.one("SELECT MAX(finished) AS t FROM jobs WHERE box=? AND id!=?", self.b["name"], self.id)
        x = db.one("SELECT legacy_busy AS t FROM boxes WHERE name=?", self.b["name"])
        return max([v["t"] for v in (r, x) if v and v["t"]] or [0])

    def idle_rate(self):
        """The board's own write rate before the job starts (its services write too). Budgets stay on raw bytes.
        Two half-length samples, keep the lower; a board busy or booted within idle_quiet_secs gets no net
        estimate, since the tail of that work would be charged to the board's idle rate."""
        secs = int(self.b.get("idle_sample_secs", 60))
        if not self.dev or secs <= 0:
            return
        half = max(1, secs // 2)
        cmd = f"awk '$3 == \"{self.dev}\" {{ print $10 }}' /proc/diskstats; cut -d' ' -f1 /proc/uptime"

        def read():
            v = (self.box.out(cmd, timeout=30).split() + ["0", "0"])[:2]
            return int(v[0] or 0), float(v[1] or 0)
        a, up = read()
        time.sleep(half)
        b, _ = read()
        time.sleep(half)
        c, _ = read()
        rates = [round((b - a) * 512 / half, 1), round((c - b) * 512 / half, 1)]
        self.wear["idle_samples_bps"] = rates
        self.wear["idle_bps"] = min(rates)
        quiet = int(self.b.get("idle_quiet_secs", 300))
        since = min(time.time() - self.last_busy(), up)
        if since < quiet:
            self.wear["idle_note"] = (f"board busy or booted {int(since)} s before the sample "
                                      f"(under {quiet} s): no net estimate")
        self.log(f"board idle write rate on {self.dev}: {self.wear['idle_bps']} B/s "
                 f"(samples {rates[0]} and {rates[1]} B/s over {half} s each)"
                 + (f"; {self.wear['idle_note']}" if "idle_note" in self.wear else ""))

    def oopses(self):
        return int(self.box.out(f"dmesg | grep -cE '{OOPS_RE}' || true", timeout=60).strip() or 0)

    def ooms(self):
        return int(self.box.out(f"dmesg | grep -cE '{OOM_RE}' || true", timeout=60).strip() or 0)

    def wait_enrolled(self, secs=900):
        """First lease on a board: the site's enrollment step adds the lab key (docs/operations.md)."""
        dl = Deadline(secs)
        while True:
            try:
                self.box.run("true", timeout=30, retries=2)
                return
            except NotEnrolled:
                db.conn().execute("UPDATE boxes SET enrolled=0 WHERE name=?", (self.b["name"],))
                if dl.expired():
                    raise
                self.phase("waiting for the lab key to be enrolled on the board")
                time.sleep(20)

    def prepare(self):
        self.wait_enrolled()
        self.touched = True
        self.phase("prepare-board")
        # prep.sh goes over stdin: nothing lands on the board before the tmpfs exists.
        with open(os.path.join(BOXSCRIPTS, "prep.sh")) as f:
            p = self.box.run(f"sh -s {self.bdir}", input=f.read(), timeout=60)
        if p.returncode != 0:
            raise JobFailed(f"board tmpfs: {p.stdout.strip()} {p.stderr.strip()}")
        for s in ("common.sh", "start.sh", "rig.sh", "quiet.sh", "xrun.sh"):
            self.box.push(os.path.join(BOXSCRIPTS, s), f"{self.bdir}/{s}")
        self.log(f"board work dir {self.bdir}: {p.stdout.strip()}; flash budget {self.budget} B")
        self.quiet_rig()
        if self.quiet_wanted:
            self.quiet_env = self.quiet()
        self.kit_serial = self.small_ram()
        if self.kit_serial:
            self.log("small-RAM board: kits unpack one at a time")
        self.oops0 = self.oopses()
        self.oom0 = self.ooms()
        self.idle_rate()
        self.s0 = self.snapshot("before")

    def quiet(self):
        """bench_quiet: stop the board's own services for the job and/or run it SCHED_FIFO; restore_board undoes it.
        Board conf: bench_quiet {mode: stop|chrt|both, stop: [init.d names without Snn], chrt_prio: 10}.
        Job params: quiet: false skips it (for an A/B), quiet_mode overrides mode."""
        q = self.b.get("bench_quiet") or {}
        mode = "off" if self.params.get("quiet") is False or not q else (self.params.get("quiet_mode") or q.get("mode", "stop"))
        self.quiet_state = {"mode": mode}
        if mode == "off":
            return {}
        if mode not in ("stop", "chrt", "both"):
            raise JobFailed(f"bench_quiet mode {mode!r}: use stop, chrt or both")
        svcs = [str(x) for x in q.get("stop", [])] if mode in ("stop", "both") else []
        prio = int(q.get("chrt_prio", 10)) if mode in ("chrt", "both") else 0
        if any(not re.fullmatch(r"[\w.-]+", x) for x in svcs) or not (prio == 0 or 1 <= prio <= 49):
            raise JobFailed("bench_quiet: service names are init.d names; chrt_prio 1-49 (under the IRQ threads)")
        out = self.box.out(f"sh {self.bdir}/quiet.sh on {self.bdir} {prio} {' '.join(svcs)}", timeout=120)
        st = self.quiet_state
        st.update({"stopped": [], "missing": [], "failed": [], "chrt": prio or None})
        for line in out.splitlines():
            f = line.split()
            if len(f) == 2 and f[0] in ("stopped", "missing", "failed"):
                st[f[0]].append(f[1])
            elif len(f) == 3 and f[0] == "rt":
                st["rt_cap"] = f"{f[1]} -> {f[2]}"
        self.log(f"bench_quiet {mode}: stopped {' '.join(st['stopped']) or 'nothing'}"
                 + (f"; missing {' '.join(st['missing'])}" if st["missing"] else "")
                 + (f"; stop failed {' '.join(st['failed'])}" if st["failed"] else "")
                 + (f"; SCHED_FIFO {prio}" if prio else "") + (f"; RT cap {st['rt_cap']}" if "rt_cap" in st else ""))
        return {"QUIET_CHRT": prio} if prio else {}

    def restore_board(self):
        """Undo quiet() and the rig binds. Safe to run twice; on any job end except a held board."""
        if not getattr(self, "touched", True):
            return
        try:
            out = self.box.run("; ".join(f"[ -f {self.bdir}/{s}.sh ] && sh {self.bdir}/{s}.sh off {self.bdir}"
                                         for s in ("quiet", "rig")) + "; true", timeout=180, retries=2).stdout
            if out.strip():
                self.log("restore: " + " ".join(out.split()))
        except Exception as e:
            self.log(f"restore: {e}", "warn")

    def check_rig(self, suites):
        self.rig = outer_dirs(d for _, s in suites for d in s.rig_dirs())
        paths = [p for _, s in suites for p in s.rig_check()]
        if not paths:
            return
        miss = self.box.out("for f in " + " ".join(shlex.quote(p) for p in paths) +
                            "; do [ -e \"$f\" ] || echo \"$f\"; done; true").split()
        if miss:
            raise JobFailed(f"rig incomplete on the board: {' '.join(miss)}")

    def quiet_rig(self):
        """Bind the rig noatime for the job: a first read of the day otherwise writes atimes to flash."""
        if not self.rig:
            return
        out = self.box.out(f"sh {self.bdir}/rig.sh on {self.bdir} " + " ".join(shlex.quote(d) for d in self.rig),
                           timeout=60).strip()
        self.log("rig: " + "; ".join(out.splitlines()))

    def small_ram(self):
        """Inventory small_ram: true, or MemTotal under small_ram_kb (default 1 GB): kits unpack one at a time."""
        if "small_ram" in self.b:
            return bool(self.b["small_ram"])
        try:
            kb = int(self.box.out("awk '/^MemTotal:/ {print $2}' /proc/meminfo", timeout=30).strip())
        except (ValueError, RuntimeError, TimeoutError):
            return False
        return kb < int(CFG.get("small_ram_kb", 1048576))

    def stream_kits(self, builds):
        """Small-RAM board: it pulls each kit from the lab when it needs one, so no tarball sits in its tmpfs.
        False (tarballs go to the board) if the board cannot reach the lab or params stream_kits is false."""
        if self.params.get("stream_kits") is False:
            return False
        try:
            srv = KitServer(self.box.addr(), self.dir, {f"kit-{k}.tgz": b["tgz"] for k, b in builds.items()})
        except OSError as e:
            self.log(f"kit stream: no server ({e}); kits go to the board as tarballs", "warn")
            return False
        for k in builds:
            r = self.box.run(f"wget -q -O /dev/null --spider {shlex.quote(srv.url + '/kit-' + k + '.tgz')}", timeout=60, retries=1)
            if r.returncode != 0:
                srv.stop()
                self.log("kit stream: the board cannot reach the lab; kits go to it as tarballs", "warn")
                return False
        self.kit_srv = srv
        self.log(f"kits stream to the board from the lab as it needs them ({', '.join(builds)}): none stored in its tmpfs")
        return True

    def stop_kits(self):
        srv, self.kit_srv = getattr(self, "kit_srv", None), None
        if srv:
            srv.stop()

    def write_env(self, env):
        if getattr(self, "kit_serial", False):
            env = dict(env, KIT_SERIAL=1)
            if getattr(self, "kit_srv", None):
                env["KIT_URL"] = self.kit_srv.url
        text = "".join(f"{k}={shlex.quote(str(v))}\n" for k, v in env.items())
        self.box.run(f"cat > {self.bdir}/env", input=text, timeout=30, check=True)

    def stage_apps(self, suites):
        """App scripts of the job's suites, plus the shared helpers (apps/support/) they source, to apps/ on the board."""
        files = [f for _, s in suites for f in s.stage(self)]
        if not files:
            return
        self.box.run(f"mkdir -p {self.bdir}/apps/support", timeout=30)
        sup = os.path.join(BOXSCRIPTS, "apps", "support")
        for n in sorted(os.listdir(sup)):
            self.box.push(os.path.join(sup, n), f"{self.bdir}/apps/support/{n}")
        for local, name in files:
            self.box.push(local, f"{self.bdir}/apps/{name}")
        self.log(f"apps staged: {' '.join(n for _, n in files)}")

    def run_detached(self, script, env, max_secs, local=None):
        self.box.push(local or os.path.join(BOXSCRIPTS, script), f"{self.bdir}/{script}")
        self.write_env(env)
        st = self.box.out(f"sh {self.bdir}/start.sh {self.bdir} {self.bdir}/{script}", timeout=30).strip()
        self.log(f"started {script} on the board: {st}")
        return self.wait(max_secs)

    def wait(self, max_secs, poll=20):
        dl, off, gone = Deadline(max_secs), 0, None
        logp = os.path.join(self.dir, "board.log")
        base_ds = self.s0["diskstats"] if self.s0 else {}
        while True:
            time.sleep(poll)
            p = dl.check_pause()
            if p:
                self.log(f"lab host was paused {int(p)} s; deadline extended, lease kept; re-checking the board", "warn")
                gone = None
                try:
                    self.box.addr(refresh=True)
                except BoxGone:
                    pass
            try:
                self.check_cancel()
            except Cancelled:
                self.kill_board()
                raise
            if dl.left() <= 0:
                self.kill_board()
                raise JobFailed(f"ran over {max_secs // 60} min")
            try:
                out = self.box.run(f"cat {self.bdir}/status; echo @@; tail -c +{off + 1} {self.bdir}/log; echo @@; "
                                   f"echo $(dmesg | grep -cE '{OOPS_RE}') $(dmesg | grep -cE '{OOM_RE}'); echo @@; cat /proc/diskstats",
                                   timeout=60, retries=2).stdout
                gone = None
            except (BoxGone, TimeoutError) as e:
                gone = gone or Deadline(600)
                if gone.expired():
                    raise Wedged(f"board unreachable for 10 min: {e}")
                continue
            status, chunk, oo, ds = (out.split("@@\n") + ["", "", "0", ""])[:4]
            if chunk:
                with open(logp, "a") as f:
                    f.write(chunk)
                off += len(chunk.encode())
            nops, nooms = (oo.split() + ["0", "0"])[:2]
            if int(nops) > self.oops0:
                self.kill_board()
                raise Wedged("kernel oops/BUG in dmesg")
            if int(nooms) > getattr(self, "oom0", 0):
                self.kill_board()
                raise OutOfMemory("OOM on the board")
            w = self.dev_written(base_ds, parse_diskstats(ds)) if base_ds else None
            if w is not None:
                with open(os.path.join(self.dir, "wear-timeline.csv"), "a") as f:   # when the writes happened
                    f.write(f"{int(time.time())},{w}\n")
            if w is not None and w + self.charged > self.budget:
                self.kill_board()
                raise FlashBudget(f"{w} B written to {self.dev} during the job (+{self.charged} B charged) "
                                  f"passes the {self.budget} B budget")
            status = status.strip()
            if status.startswith("done"):
                rc = int(status.split()[1]) if len(status.split()) > 1 else -1
                self.log(f"board script finished rc={rc}")
                return rc

    def kill_board(self):
        """Stop the job's script and everything it started (its group, its chroot's processes, a GPU lock holder)."""
        try:
            out = self.box.run(reap_cmd(self.bdir), timeout=60, retries=1).stdout
            for line in out.splitlines():
                if line.startswith("reap:"):
                    self.log(line, "warn" if "still held" in line else "info")
        except Exception:
            pass

    def pull_out(self, tag=""):
        tgz = os.path.join(self.dir, f"out{tag}.tgz")
        if self.box.pull_tar(f"{self.bdir}/out", tgz):
            with tarfile.open(tgz) as tf:
                safe_extract_tar(tf, os.path.join(self.dir, "out"))

    def collect(self, tag=""):
        self.phase("collect")
        self.pull_out(tag)
        s1 = self.snapshot(f"after{tag}")
        key = f"job{tag}"
        if self.s0 and s1["uptime"] > self.s0["uptime"]:
            self.wear[key] = self.written(self.s0, s1)
        else:
            self.wear[key + "_note"] = "board rebooted during the job: counters not comparable"
        for dev, w in self.wear.get(key, {}).items():
            db.wear(self.b["name"], f"bytes_written:{dev}", w["bytes_written"], self.id)
        self.wear["charged"] = self.charged
        if s1.get("extra"):
            db.wear(self.b["name"], "emmc_life", s1["extra"], self.id)
        total = self.wear.get(key, {}).get(self.dev, {}).get("bytes_written")
        if total is not None and "idle_bps" in self.wear and "idle_note" not in self.wear:
            bg = int(self.wear["idle_bps"] * (s1["t"] - self.s0["t"]))
            self.wear[key + "_background_est"] = bg
            self.wear[key + "_net_est"] = max(0, total - bg)
            db.wear(self.b["name"], f"net_est:{self.dev}", max(0, total - bg), self.id)
            self.log(f"wrote {total} B on {self.dev}; the board's idle rate accounts for ~{bg} B")
        elif total is not None:
            self.log(f"wrote {total} B on {self.dev}")
        if total is not None and total + self.charged > self.budget:
            raise FlashBudget(f"{total} B written during the job passes the {self.budget} B budget")

    def cleanup_board(self):
        self.stop_kits()
        self.restore_board()
        try:
            self.box.run(f"rm -rf {self.bdir}; rmdir /tmp/sgxlab 2>/dev/null; grep -q ' /tmp/sgxlab ' /proc/mounts "
                         f"&& [ -z \"$(ls /tmp/sgxlab)\" ] && umount /tmp/sgxlab; true", timeout=60, retries=2)
        except Exception as e:
            self.log(f"cleanup: {e}", "warn")

    # override
    def resolve(self):
        """Lab-side preparation before taking a board (artifact downloads)."""

    def execute(self):
        raise NotImplementedError


def outer_dirs(dirs):
    """Drop dirs inside another listed dir: one bind covers them."""
    ds = sorted({d.rstrip("/") for d in dirs if d})
    return [d for d in ds if not any(d != o and d.startswith(o + "/") for o in ds)]


def wedge(job, why, cycle_ok=True):
    """Stop, capture what we can, hold the board. Power-cycle only where the inventory allows it."""
    name = job.b["name"]
    job.log(f"STOP: {why}", "error")
    try:
        job.snapshot("wedge")
    except Exception:
        pass
    leases.set_health(name, "needs_attention", f"job {job.id}: {why}")
    if cycle_ok and job.b["policy"].get("auto_power_cycle") and "unreachable" in why:
        try:
            r = inventory.plugin(job.b, "power").cycle(f"job {job.id} wedge: {why}",
                                                       job.b["policy"].get("power_off_secs", 12))
            job.log(f"auto power cycle: {r}", "warn")
        except Exception as e:
            job.log(f"power cycle refused/failed: {e}", "error")


def run_job(job):
    """Runs execute() with the board lease granted. Returns (status, error). A job that ends without holding the
    board also removes its work dir there: the tmpfs of a small-RAM board has no room for a failed job's kits."""
    def drop():
        if getattr(job, "touched", False):
            job.cleanup_board()
        else:
            job.restore_board()
    try:
        job.execute()
        return "done", None
    except Cancelled:
        drop()
        return "cancelled", "cancelled"
    except Wedged as e:
        wedge(job, str(e))
        return "error", f"board needs attention: {e}"
    except OutOfMemory as e:
        job.log(f"STOP: {e}", "error")      # the job failed; the board is fine: no needs_attention
        drop()
        return "error", str(e)
    except FlashBudget as e:
        wedge(job, f"flash budget: {e}", cycle_ok=False)
        return "error", f"board held: {e}"
    except NotEnrolled as e:
        return "failed", str(e)
    except BoxGone as e:
        wedge(job, f"unreachable: {e}")
        return "error", str(e)
    except Exception as e:
        job.log(traceback.format_exc(), "error")
        drop()
        return "failed", f"{type(e).__name__}: {e}"
    finally:
        getattr(job, "stop_kits", lambda: None)()
