"""gate: base vs candidate with the board's case suites (dEQP, piglit), cases that differ rerun twice.

kind=userspace (default): base and candidate userspace kits in board tmpfs, same boot, installed kernel.
kind=kernel: each side's kernel on its own one-shot RAM boot (board plugin), base userspace on both;
             experimental until proven on hardware."""
import os
import re
import tarfile
from . import basecache, builds
from .base import Job, JobFailed
from .. import compare, inventory


class Gate(Job):
    kind = "gate"

    def suites(self):
        want = self.params.get("suites")
        s = inventory.suites_of(self.b, "cases")
        s = [x for x in s if not want or x[0] in want]
        if not s:
            raise JobFailed(f"{self.b['name']} has no case suites{' named ' + ','.join(want) if want else ''}")
        return s

    def gate_kind(self):
        k = self.params.get("kind", "userspace")
        return "userspace" if k == "mesa" else k

    def resolve(self):
        sides = ("base", "cand") if self.gate_kind() == "userspace" else ("base",)
        roles = [x.conf["source"] for _, x in self.suites() if x.conf.get("source")]
        self.builds = builds.resolve_userspace(self, sides, roles)

    def run_suites(self, kits):
        rc = 0
        for name, s in self.suites():
            self.phase(f"run-{name}")
            env = s.env(self, kits)
            basecache.load(self, s, env, kits)
            try:
                r = self.run_detached(s.script, env, self.max_secs())
            except JobFailed:
                self.keep_base(s)
                raise
            rc = rc or r
            if r == 70:
                break
        return rc

    def execute(self):
        self.wait_enrolled()
        self.check_rig(self.suites())
        kind = self.gate_kind()
        if kind == "userspace":
            self.prepare()
            builds.push(self, self.builds)
            self.bp.release_gpu(self)
            rc = self.run_suites(["base", "cand"])
            self.collect()
            if rc == 0:
                for _, s in self.suites():
                    basecache.store(self, s)
        elif kind == "kernel":
            rc = self.kernel_gate()
        else:
            raise JobFailed(f"unknown gate kind {kind}")
        self.analyse(rc)
        self.cleanup_board()

    def keep_base(self, suite):
        """A job that ran out of time or stopped still leaves its finished base lists for the next try."""
        try:
            self.pull_out()
            basecache.store(self, suite)
        except Exception as e:
            self.log(f"base cache: not kept ({e})", "warn")

    def kernel_gate(self):
        if not self.params.get("experimental"):
            raise JobFailed("kernel gates are experimental until proven on hardware: pass experimental=true")
        if not self.bp.boots_kernels:
            raise JobFailed(f"{self.b['name']} ({self.bp.plugin_name}) does not boot test kernels")
        sides = {s: builds.resolve_kernel(self, s)[0] for s in ("cand", "base")}
        for d in sides.values():
            self.bp.check_kernel(d)
        rc = 0
        for side, kdir in sides.items():
            self.phase(f"boot-{side}")
            self.bp.boot_test(self, kdir)
            try:
                self.prepare()
                mt = os.path.join(self.dir, f"mod-{side}.tgz")
                with tarfile.open(mt, "w:gz") as tf:
                    tf.add(os.path.join(kdir, "modules"), arcname="mod")
                self.box.push_tar(mt, self.bdir)
                self.box.push_tar(self.builds["base"]["tgz"], self.bdir)
                if side != "base":
                    self.box.run(f"mv {self.bdir}/kit-base {self.bdir}/kit-{side}", timeout=30, check=True)
                self.bp.release_gpu(self)
                self.log(f"{side} modules: {self.bp.load_modules(self, self.bdir + '/mod')}")
                r = self.run_suites([side])
                rc = rc or r
                self.collect(tag=f"-{side}")
            finally:
                self.phase(f"restore-{side}")
                self.bp.restore(self)
            if r == 70:
                break
        return rc

    def analyse(self, rc):
        out = os.path.join(self.dir, "out")
        lists, faults = {}, {}
        for name, s in self.suites():
            parsed = s.parse(out, ["base", "cand"], self)
            lists.update(compare.cases(parsed))
            for k, v in (parsed.get("faults") or {}).items():
                faults.setdefault(k, {}).update(v)
        logp = os.path.join(self.dir, "board.log")
        log = open(logp).read() if os.path.exists(logp) else ""
        regress = sum(len(v["regressions"]) for v in lists.values())
        # no case passed on either kit (all skipped, missing or failing): the list tested nothing
        not_run = sorted(m for m, v in lists.items() if v["cases"] == 0 or not (v["base_pass"] or v["cand_pass"]))
        self.result = {"rc": rc, "lists": lists, "builds": self.params.get("builds", {}),
                       "faults": {k: dict(sorted(((t, n) for t, n in v.items() if n), key=lambda x: -x[1]))
                                  for k, v in faults.items()} or None,
                       "base_cached": sorted(re.findall(r"^== (\S+)-base: \d+ results \(cached\)", log, re.M)) or None,
                       "stop": "STOP: oops" in log, "wear": self.wear, "not_run": not_run,
                       "rs_end": next((l for l in reversed(log.splitlines()) if l.startswith("== end")), "")}
        self.result["verdict"] = "error" if not lists or not_run or rc != 0 else ("failure" if regress else "success")
