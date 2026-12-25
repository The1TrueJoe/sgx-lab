"""Board plugins: how a board gets the kernel under test, and what that costs in flash writes.

Every board plugin declares flash_budget_bytes (per job). The core measures writes to the board's storage
device during the job and stops the job, holding the board, when the budget is gone, whatever the plugin
does (lab/jobs/base.py). A plugin also charges its own deliberate writes (a boot hook) before making them.
"""
import hashlib
import os
import re
import secrets as pysecrets
import shutil
import subprocess
from . import Plugin, register
from .. import db
from ..clock import Deadline
from ..config import APP, CFG

HOOK_TEMPLATE = os.path.join(APP, "lab", "box", "S00labboot.in")
MODULES = ["drm_exec", "drm_gpuvm", "gpu-sched", "drm_shmem_helper", "powervr_sgx"]


class BootRefused(Exception):
    pass


def lab_ip_for(box_ip):
    if CFG.get("lab_ip"):
        return CFG["lab_ip"]
    out = subprocess.run(["ip", "-o", "route", "get", box_ip], capture_output=True, text=True).stdout.split()
    return out[out.index("src") + 1]


class Board(Plugin):
    boots_kernels = False

    @property
    def flash_budget_bytes(self):
        return int(self.conf.get("flash_budget_bytes", 16 << 20))

    def policy(self, key):
        return bool(self.board.get("policy", {}).get(key))

    def check_kernel(self, kdir):
        raise BootRefused(f"{self.board['name']} does not boot test kernels ({self.plugin_name})")

    def boot_test(self, job, kdir):
        raise BootRefused(f"{self.board['name']} does not boot test kernels ({self.plugin_name})")

    def restore(self, job):
        pass

    def on_test_kernel(self, job):
        return False

    def release_gpu(self, job):
        """Stop whatever holds the GPU on this board (a display service) so a test owns it."""
        cmd = self.conf.get("gpu_release_cmd")
        if cmd:
            job.box.run(cmd, timeout=60)

    def load_modules(self, job, moddir):
        """insmod a module set staged in board tmpfs onto the running kernel."""
        order = " ".join(self.conf.get("modules", MODULES))
        load = (f"cd {moddir} && for m in {order}; do [ -f $m.ko ] || continue; "
                "grep -q \"^$(echo $m | tr - _) \" /proc/modules && continue; insmod $m.ko || exit 1; done; "
                "ls /dev/dri; dmesg | grep -i powervr | tail -3")
        return job.box.out(load, timeout=120).strip()

    def reboot(self, job, why):
        if not self.policy("unattended_reboot"):
            raise BootRefused(f"{self.board['name']}: policy forbids unattended reboots")
        job.log(f"reboot: {why}")
        job.box.run("sync; (sleep 1; reboot) > /dev/null 2>&1 &", timeout=30, retries=1)

    def wait_up(self, job, secs=None):
        """Wait for the board after a reboot. Host pauses extend the wait; the lease is never dropped."""
        import time
        dl = Deadline(secs or int(self.conf.get("boot_wait_secs", 900)))
        time.sleep(45)
        while not dl.expired():
            try:
                job.box.addr(refresh=True)
                if job.box.alive():
                    return job.box.out("uname -r", timeout=30).strip()
            except Exception:
                pass
            time.sleep(10)
        return None


@register("board", "running")
class Running(Board):
    """Test on the kernel the board runs now (GPU driver built in or already loaded). Writes nothing."""
    @property
    def flash_budget_bytes(self):
        return int(self.conf.get("flash_budget_bytes", 4 << 20))


_SAFE = re.compile(r"^[^'\n]*$")


@register("board", "kexec-tmpfs")
class KexecTmpfs(Board):
    """One-shot network RAM boot: a small hook in the init dir (the only flash write, charged to the budget)
    deletes itself, pulls the kernel over HTTP from the lab into a tmpfs and kexecs it. Any failure falls
    through to the normal boot; a plain reboot returns the board to its installed kernel.

    conf: cmdline (required), ramboot_marker (a cmdline arg only the test boot has; required),
          require_config [exact config lines the artifact must have], kernel_file (bzImage), initrd_file,
          hook_path (/etc/init.d/S00labboot), guard_arg, env_file, extra_var, carry_prefix, iface (eth0),
          tmpfs_mb (96), test_release, gpu_release_cmd, modules, boot_wait_secs, flash_budget_bytes."""
    boots_kernels = True

    def _c(self, k, default=""):
        v = str(self.conf.get(k, default) or "")
        if not _SAFE.match(v):
            raise BootRefused(f"{k}: quotes and newlines are not allowed")
        return v

    def check_kernel(self, kdir):
        kf = os.path.join(kdir, self.conf.get("kernel_file", "bzImage"))
        if not os.path.exists(kf):
            raise BootRefused(f"{kdir}: no {os.path.basename(kf)}")
        req = self.conf.get("require_config") or []
        if req:
            cfgp = os.path.join(kdir, "config")
            have = set(open(cfgp).read().splitlines()) if os.path.exists(cfgp) else set()
            miss = [r for r in req if r not in have]
            if miss:
                raise BootRefused(f"{self.board['name']} RAM-boots only kernels with {', '.join(req)}; "
                                  f"this artifact lacks {', '.join(miss)} (refusing)")

    def on_test_kernel(self, job):
        return self.conf["ramboot_marker"] in job.box.out("cat /proc/cmdline").split()

    def hook(self, url, km, initrd):
        ev = self._c("extra_var")
        if ev and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", ev):
            raise BootRefused("extra_var must be a shell variable name")
        if self.conf["ramboot_marker"] not in self.conf["cmdline"].split():
            raise BootRefused("cmdline must carry ramboot_marker, or the lab cannot tell the boots apart")
        sub = {"@HOOK@": self._c("hook_path", "/etc/init.d/S00labboot"), "@GUARD@": self._c("guard_arg"),
               "@URL@": url, "@MD5@": km, "@ENV_FILE@": self._c("env_file"), "@EXTRA_VAR@": ev,
               "@CARRY_PREFIX@": self._c("carry_prefix"), "@IFACE@": self._c("iface", "eth0"),
               "@TMPFS_MB@": str(int(self.conf.get("tmpfs_mb", 96))), "@INITRD@": "1" if initrd else "0",
               "@CMDLINE@": self._c("cmdline")}
        text = open(HOOK_TEMPLATE).read()
        for k, v in sub.items():
            text = text.replace(k, v)
        return text

    def boot_test(self, job, kdir):
        if not self.policy("unattended_ramboot"):
            raise BootRefused(f"{self.board['name']}: policy forbids unattended RAM boots")
        self.check_kernel(kdir)
        box = job.box
        if self.on_test_kernel(job):
            raise BootRefused("board is on a RAM boot already: return it to the normal boot first")
        token = pysecrets.token_hex(12)
        d = os.path.join(CFG["jobs_dir"], str(job.id), "boot", token)
        os.makedirs(d)
        shutil.copy2(os.path.join(kdir, self.conf.get("kernel_file", "bzImage")), os.path.join(d, "kernel"))
        initrd = self.conf.get("initrd_file")
        if initrd:
            shutil.copy2(os.path.join(kdir, initrd), os.path.join(d, "initrd"))
        from .sources import md5
        km = md5(os.path.join(d, "kernel"))
        url = f"http://{lab_ip_for(box.addr())}:{CFG['http_port']}/boot/{job.id}/{token}"
        hook = self.hook(url, km, initrd)
        hp = self._c("hook_path", "/etc/init.d/S00labboot")
        job.charge(len(hook) * 2, "boot hook (write + rename)")
        box.run(f"cat > '{hp}.new' && chmod 755 '{hp}.new' && mv '{hp}.new' '{hp}'", input=hook, timeout=30, check=True)
        have = box.out(f"md5sum '{hp}' | cut -d' ' -f1").strip()
        if have != hashlib.md5(hook.encode()).hexdigest():
            box.run(f"rm -f '{hp}'", timeout=30)
            raise BootRefused("hook md5 mismatch: not rebooting")
        job.log(f"hook armed ({len(hook)} bytes on flash), kernel md5 {km} at {url}")
        db.wear(self.board["name"], "ramboot_hook_bytes", len(hook), job.id)
        self.reboot(job, "one-shot RAM boot of the test kernel")
        rel = self.wait_up(job)
        if rel is None:
            raise TimeoutError("board did not come back after the RAM boot (needs attention)")
        fetched = os.path.exists(os.path.join(d, ".fetched"))
        if not self.on_test_kernel(job):
            raise RuntimeError(f"booted {rel} without {self.conf['ramboot_marker']} (fetched={fetched}): hook fell through")
        want = self.conf.get("test_release")
        if want and rel != want:
            raise RuntimeError(f"booted {rel}, not {want}")
        job.log(f"test kernel up: {rel} (fetched over HTTP: {fetched})")
        return rel

    def restore(self, job):
        hp = self._c("hook_path", "/etc/init.d/S00labboot")
        self.reboot(job, "back to the normal boot")
        rel = self.wait_up(job)
        if rel is None:
            raise TimeoutError("board did not come back to its normal boot (needs attention)")
        if self.on_test_kernel(job) or job.box.out(f"ls '{hp}' 2>/dev/null; true").strip():
            raise RuntimeError("normal boot not reached (test kernel or hook still there)")
        job.log(f"back on the normal boot: {rel}")
        return rel


@register("board", "uboot-sd-oneshot")
class UBootSDOneshot(Board):
    """U-Boot boards that run from SD: a one-shot boot of a kernel fetched to RAM (tftp/wget in U-Boot or a
    kexec from the SD system). Planned: declared so inventories can name it. Never writes NAND."""
    boots_kernels = True

    def boot_test(self, job, kdir):
        raise NotImplementedError("uboot-sd-oneshot: not written yet")


@register("board", "ce4100-ramboot")
class CE4100Ramboot(Board):
    """CE4100 set-top boxes whose firmware verifies its kernel: the vendor system jumps into a kernel and
    initramfs held in RAM. Planned: staging must be all tmpfs (the vendor /data is NAND). Never writes NAND."""
    boots_kernels = True

    def boot_test(self, job, kdir):
        raise NotImplementedError("ce4100-ramboot: not written yet")
