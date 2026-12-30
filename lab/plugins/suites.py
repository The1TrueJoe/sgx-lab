"""Test suites. Each runs a board-side script from lab/box in the job's tmpfs dir and parses what it left
in out/ into one of three common shapes, which the core compares (lab/compare.py):

  cases:   {"lists": {name: {"runs": {kit: {test: status}}, "reruns": {kit: [{test: status}, ...]}}}}
  metrics: {"metrics": {name: {kit: [values]}}}, plus "lower_better": [names]
  plain:   {"rc": n}

A board enables suites in its inventory: suites: {<name>: {plugin: <name>, ...options}}.
"""
import csv
import os
import re
from collections import defaultdict
from . import Plugin, register


def read_csv(path):
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return {r[0]: r[1] for r in csv.reader(f) if len(r) >= 2 and r[0] != "Test"}


def read_lines(path):
    if not os.path.exists(path):
        return []
    with open(path, errors="replace") as f:
        return [x.rstrip("\n") for x in f if x.strip()]


class Suite(Plugin):
    shape = "plain"
    script = None
    extra_scripts = ()

    def rig_check(self):
        """Paths that must exist on the board."""
        return list(self.conf.get("check", []))

    def rig_dirs(self):
        """Board dirs the suite reads; the job binds them noatime (lab/box/rig.sh)."""
        return list(self.conf.get("rig_dirs") or [self.conf[k] for k in ("root", "folder", "libs") if self.conf.get(k)])

    def env(self, job, kits):
        return {}

    def stage(self, job):
        """[(local file, name under the job's apps/ dir)] to push to the board."""
        return []

    def parse(self, out, kits):
        return {}


class CaseSuite(Suite):
    shape = "cases"

    def lists(self, job):
        return []

    def dirname(self, lst, kit):
        return f"{lst}-{kit}"

    def parse(self, out, kits, lists=()):
        res = {}
        for lst in lists:
            res[lst] = {"runs": {k: read_csv(f"{out}/{self.dirname(lst, k)}/results.csv") for k in kits},
                        "reruns": {k: [read_csv(f"{out}/{self.dirname(lst, k + '-r' + str(i))}/results.csv")
                                       for i in (1, 2)] for k in kits},
                        "base_subset": read_lines(f"{out}/{lst}-scope.txt") == ["fails"]}
        return {"lists": res}


@register("suite", "deqp")
class Deqp(CaseSuite):
    """dEQP mustpass lists through deqp-runner. conf: root (dEQP dir with deqp-runner, deqp-<mod>,
    mustpass/<mod>-main.txt), mods [gles2, gles3], jobs, timeout."""
    script = "deqp.sh"

    def rig_check(self):
        r = self.conf["root"]
        mods = self.conf.get("mods", ["gles2", "gles3"])
        return super().rig_check() or [f"{r}/deqp-runner"] + [f"{r}/deqp-{m}" for m in mods] + \
            ([f"{r}/gles2/shaders/invalid_texture_functions.test"] if "gles2" in mods else [])

    def mods(self, job):
        return job.params.get("mods") or self.conf.get("mods", ["gles2", "gles3"])

    def env(self, job, kits):
        p = job.params
        return {"KITS": " ".join(kits), "MODS": " ".join(self.mods(job)), "FILTER": p.get("filter", "."),
                "JOBS": p.get("jobs", self.conf.get("jobs", 3)), "DEQP": self.conf["root"],
                "TIMEOUT": p.get("timeout", self.conf.get("timeout", 60)), "RERUN_MAX": p.get("rerun_max", 500)}

    def parse(self, out, kits, job=None):
        res = super().parse(out, kits, self.mods(job) if job else ["gles2", "gles3"])
        res["lists"] = {f"dEQP-{k.upper()}": v for k, v in res["lists"].items()}
        return res


@register("suite", "deqp-direct")
class DeqpDirect(CaseSuite):
    """dEQP run as one process per restart, no deqp-runner (small single-core boards). conf: root (board dir with
    deqp-<mod> and <list>.txt case lists, one case a line); mod (gles2); lists (names, default [gles2-main]);
    source (source role of the kit; default the userspace kit); status (debugfs status file glob: the job stops
    if the GPU firmware stops and logs resets); setup (a shell snippet run once before the runs, e.g. loading the
    kernel module). Job params: lists, filter (grep -E on case names), rerun_max, base_scope (fails, the default: the candidate runs in full and the base only on the cases it did not pass; all: both in full), base_cache (false: do not reuse cached base results)."""
    script = "deqp-direct.sh"
    base_cache = True   # lab/jobs/basecache.py

    def rig_check(self):
        r, m = self.conf["root"].rstrip("/"), self.conf.get("mod", "gles2")
        return super().rig_check() or [f"{r}/deqp-{m}"] + [f"{r}/{n}.txt" for n in self.conf.get("lists", ["gles2-main"])] + \
            ([f"{r}/gles2/shaders/invalid_texture_functions.test"] if m == "gles2" else [])

    def rig_dirs(self):
        return list(self.conf.get("rig_dirs") or [self.conf["root"]])

    def lists(self, job):
        return list(job.params.get("lists") or self.conf.get("lists", ["gles2-main"]))

    def env(self, job, kits):
        c, p = self.conf, job.params
        for n in self.lists(job):
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", n):
                raise ValueError(f"deqp-direct list {n!r}: letters, digits, . _ - only")
        role = c.get("source", "userspace")
        return {"KITS": " ".join(kits), "KITDIR": "kit-" if role == "userspace" else f"kit-{role}-",
                "ROOT": c["root"].rstrip("/"), "MOD": c.get("mod", "gles2"),
                "LISTS": " ".join(self.lists(job)), "FILTER": p.get("filter", "."),
                "STATUS": c.get("status", ""), "SETUP": c.get("setup", ""), "RERUN_MAX": p.get("rerun_max", 500),
                "BASE_SCOPE": p.get("base_scope", "fails")}

    def parse(self, out, kits, job=None):
        return super().parse(out, kits, self.lists(job) if job else self.conf.get("lists", ["gles2-main"]))


@register("suite", "piglit")
class Piglit(CaseSuite):
    """piglit through piglit-runner. conf: root (dir with piglit-runner), folder (piglit tree with tests/
    and bin/; default root), libs (extra library dir, e.g. waffle), profile (gpu)."""
    script = "piglit.sh"

    def rig_check(self):
        f = self.conf.get("folder", self.conf["root"])
        return super().rig_check() or [f"{self.conf['root']}/piglit-runner", f"{f}/tests", f"{f}/bin"]

    def env(self, job, kits):
        p = job.params
        return {"KITS": " ".join(kits), "PROFILE": p.get("profile", self.conf.get("profile", "gpu")),
                "FILTER": p.get("filter", "."), "JOBS": p.get("jobs", self.conf.get("jobs", 3)),
                "PIGLIT": self.conf["root"], "PIGLIT_FOLDER": self.conf.get("folder", self.conf["root"]),
                "PIGLIT_LIBS": self.conf.get("libs", ""), "TIMEOUT": p.get("timeout", 60), "RERUN_MAX": p.get("rerun_max", 200)}

    def dirname(self, lst, kit):
        return f"piglit-{kit}"

    def parse(self, out, kits, job=None):
        return super().parse(out, kits, ["piglit"])


@register("suite", "piglit-gl")
class PiglitGL(CaseSuite):
    """Desktop-GL piglit under Xorg/GLX (modesetting + glamor) in a chroot that holds piglit, Xorg and glvnd.
    The kit stays in the job tmpfs, bound into the chroot. conf: chroot; runner, folder, libs (paths inside
    the chroot); source (the board's source role for the GL kit, e.g. one taken from a .deb; default the
    userspace kit); drm_driver; connector; edid (a board file: forces the connector on with no monitor);
    include [regexes]; profile (gpu); env {extra test env}; jobs; timeout; pass_min. Job params: faults "fail"|"all"
    runs each such test alone afterwards and counts the GPU fault/reset/timeout lines it causes (result "faults",
    out/piglit-gl-faults-<kit>.csv); faults_max (300); env, include, filter, jobs (1 for a serial main pass)."""
    script = "piglit-gl.sh"

    def rig_check(self):
        r = self.conf["chroot"].rstrip("/")
        return super().rig_check() or [f"{r}{self.conf['runner']}", f"{r}{self.conf['folder']}/tests",
                                       f"{r}/usr/lib/xorg/Xorg"] + ([self.conf["edid"]] if self.conf.get("edid") else [])

    def rig_dirs(self):
        return list(self.conf.get("rig_dirs") or [self.conf["chroot"]])

    def env(self, job, kits):
        p, c = job.params, self.conf
        env = dict(c.get("env") or {})
        env.update(p.get("env") or {})
        for k, v in env.items():
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", str(k)) or re.search(r"[\s'\"$`\\;&|<>]", str(v)):
                raise ValueError(f"piglit-gl env {k}={v!r}: names are A-Z0-9_, values have no spaces or shell characters")
        include = p.get("include") or c.get("include", [])
        role = c.get("source", "userspace")
        return {"KITS": " ".join(kits), "KITDIR": "kit-" if role == "userspace" else f"kit-{role}-",
                "ROOT": c["chroot"].rstrip("/"), "RUNNER": c["runner"], "PIGLIT_FOLDER": c["folder"],
                "PIGLIT_LIBS": c.get("libs", ""), "PROFILE": p.get("profile", c.get("profile", "gpu")),
                "INCLUDE": "\n".join(include), "FILTER": p.get("filter", ""),
                "JOBS": p.get("jobs", c.get("jobs", 3)), "TIMEOUT": p.get("timeout", c.get("timeout", 120)),
                "RERUN_MAX": p.get("rerun_max", 200), "PASS_MIN": c.get("pass_min", 120),
                "FAULTS": {"fail": "fail", "all": "all"}.get(p.get("faults"), ""), "FAULTS_MAX": int(p.get("faults_max", 300)),
                "DRM_DRIVER": c.get("drm_driver", ""), "CONNECTOR": c.get("connector", "HDMI-A-1"),
                "EDID": c.get("edid", ""), "EXTRA_ENV": " ".join(f"{k}={v}" for k, v in env.items())}

    def dirname(self, lst, kit):
        return f"piglit-gl-{kit}"

    def parse(self, out, kits, job=None):
        res = super().parse(out, kits, ["piglit-gl"])
        faults = {}
        for k in kits:
            rows = [r for r in (read_lines(f"{out}/piglit-gl-faults-{k}.csv")) if r.count(",") >= 2]
            if rows:
                faults[k] = {r.rsplit(",", 2)[0]: int(r.rsplit(",", 2)[1]) for r in rows}
        if faults:
            res["faults"] = faults       # per kit {test: GPU fault lines it caused when run alone}
        return res


class MetricSuite(Suite):
    """Perf suites share bench.sh, so all metrics of one job come from the same interleaved rounds."""
    shape = "metrics"
    script = "bench.sh"
    part = None
    lower_better = ()
    opt_in = False

    def env(self, job, kits):
        return {}


@register("suite", "sgx-bench")
class SgxBench(MetricSuite):
    """The kit's own test programs (tests/sgx_perfmicro, sgx_es2gears, sgx_drawcpu, sgx_bigscene)."""
    part = "sgx-bench"
    lower_better = ("bigscene-ms", "drawcpu-us")


@register("suite", "glmark2")
class Glmark2(MetricSuite):
    """glmark2 installed on the board. conf: bin (glmark2-es2-drm), args."""
    part = "glmark2"

    def env(self, job, kits):
        e = {"GLMARK": self.conf.get("bin", "glmark2-es2-drm")}
        if self.conf.get("args"):
            e["GLMARK_ARGS"] = self.conf["args"]
        return e


def app_script(name):
    """apps/<name>.sh: the site's own dir (next to its inventory) first, then the ones that ship with the lab."""
    import re
    from ..config import CFG, APP
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise ValueError(f"app name {name!r}: letters, digits, . _ - only")
    for d in (os.path.join(os.path.dirname(CFG["inventory_dir"].rstrip("/")), "apps"),
              os.path.join(APP, "lab", "box", "apps")):
        p = os.path.join(d, f"{name}.sh")
        if os.path.isfile(p):
            return p
    raise ValueError(f"no app script apps/{name}.sh (site apps dir or lab/box/apps)")


class AppSuite(MetricSuite):
    """Metric suites that run app scripts (apps/<name>.sh, each printing "fps <n>")."""
    def names(self, job):
        return list(job.params.get("apps") or self.conf.get("apps", []))

    def stage(self, job):
        return [(app_script(n), f"{n}.sh") for n in self.names(job)]


@register("suite", "app-fps")
class AppFps(AppSuite):
    """App FPS on the board itself, on the kit's libraries (scripts print "fps <n>"). conf: apps [names]."""
    part = "app-fps"

    def env(self, job, kits):
        return {"APPS": " ".join(self.names(job))}


@register("suite", "x-apps")
class XApps(AppSuite):
    """Apps on a desktop: Xorg (modesetting + glamor) on each kit in a chroot, one app script at a time,
    rounds alternating base and candidate. A script runs in the chroot with DISPLAY, KIT (the kit dir), JOB,
    SECS (the measuring window) and prints "fps <n>". conf: chroot; apps [names]; source (the board's source
    role for the GL kit, e.g. a .deb; default the userspace kit); drm_driver; connector; edid; secs (60,
    job param app_secs overrides); env {extra env for the apps}."""
    part = "x-apps"
    opt_in = True   # slow (minutes per app per round): only when a job names the suite

    def rig_check(self):
        r = self.conf["chroot"].rstrip("/")
        return super().rig_check() or [f"{r}/usr/lib/xorg/Xorg"] + ([self.conf["edid"]] if self.conf.get("edid") else [])

    def rig_dirs(self):
        return list(self.conf.get("rig_dirs") or [self.conf["chroot"]])

    def env(self, job, kits):
        c = self.conf
        if not self.names(job):
            raise ValueError("x-apps: no apps (job param apps, or conf apps)")
        bad = [f"{k}={v}" for k, v in (c.get("env") or {}).items() if any(ch.isspace() for ch in f"{k}{v}")]
        if bad:
            raise ValueError(f"x-apps env values may not hold spaces: {bad}")
        role = c.get("source", "userspace")
        return {"ROOT": c["chroot"].rstrip("/"), "XKITDIR": "kit-" if role == "userspace" else f"kit-{role}-",
                "XAPPS": " ".join(self.names(job)), "XSECS": job.params.get("app_secs", c.get("secs", 60)),
                "DRM_DRIVER": c.get("drm_driver", ""), "CONNECTOR": c.get("connector", "HDMI-A-1"),
                "EDID": c.get("edid", ""), "EXTRA_ENV": " ".join(f"{k}={v}" for k, v in (c.get("env") or {}).items())}


def parse_bench(out):
    data = defaultdict(lambda: defaultdict(list))
    p = os.path.join(out, "bench.txt")
    if os.path.exists(p):
        for line in open(p):
            f = line.split()
            if len(f) == 4:
                try:
                    data[f[2]][f[1]].append(float(f[3]))
                except ValueError:
                    pass
    return {m: dict(v) for m, v in data.items()}


@register("suite", "smoke")
class Smoke(Suite):
    """Module load/unload cycles with dmesg checks. conf: cycles."""
    script = "smoke.sh"

    def env(self, job, kits):
        return {"CYCLES": job.params.get("cycles", self.conf.get("cycles", 5))}


@register("suite", "custom")
class Custom(Suite):
    """A maintainer's script (MCP/CLI only, never from a PR)."""
