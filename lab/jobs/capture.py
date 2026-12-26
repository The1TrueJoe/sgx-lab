"""capture: stills and a clip of real apps on one build, published for the project site (lab/media.py)."""
import os
from . import builds
from .base import Job, JobFailed
from .. import inventory, media

DEFAULT_SLOTS = ["glmark2", "jellyfish", "supertuxkart", "webgl2", "clip"]


class Capture(Job):
    kind = "capture"

    def __init__(self, row, b):
        super().__init__(row, b)
        self.quiet_wanted = False

    def suites(self):
        s = [x for x in inventory.suites_of(self.b, "metrics") if x[0] in (self.params.get("suite") or []) or
             (not self.params.get("suite") and x[1].plugin_name == "x-apps")]
        if not s:
            raise JobFailed(f"{self.b['name']} has no x-apps suite")
        return s

    def resolve(self):
        roles = [x.conf["source"] for _, x in self.suites() if x.conf.get("source")]
        self.builds = builds.resolve_userspace(self, ("cand",), roles=roles)

    def slots(self):
        return list(self.params.get("slots") or media.conf().get("slots") or DEFAULT_SLOTS)

    def execute(self):
        (_, xs), = self.suites()[:1]
        self.wait_enrolled()
        self.check_rig(self.suites())
        self.prepare()
        builds.push(self, self.builds)
        class _S:   # stage the cap-<slot>.sh scripts of the requested slots
            def stage(_, job, slots=self.slots()):
                from ..plugins.suites import app_script
                return [(app_script(f"cap-{s}"), f"cap-{s}.sh") for s in slots]
        self.stage_apps([("capture", _S())])
        self.bp.release_gpu(self)
        self.phase("capture")
        env = {"KITS": "cand", "SLOTS": " ".join(self.slots())}
        env.update(xs.env(self, ["cand"]))
        env.pop("XAPPS", None)
        rc = self.run_detached("capture.sh", env, self.max_secs(2))
        self.collect()
        outdir = os.path.join(self.dir, "media")
        os.makedirs(outdir, exist_ok=True)
        files, entries, notes = media.build(self, outdir)
        url = None
        if files and rc == 0:
            manifest = media.merge(self.b["core"], entries)
            try:
                url = media.publish(files, manifest)
            except Exception as e:
                notes.append(f"publish failed: {e}")
        self.result = {"rc": rc, "published": url, "frames": [e["file"] for e in entries], "notes": notes,
                       "wear": self.wear, "builds": self.params.get("builds", {}),
                       "verdict": "success" if entries and rc == 0 and url else "error"}
        self.cleanup_board()
