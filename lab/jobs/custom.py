"""custom: a maintainer's script (from MCP or the CLI only, never from a PR) run in the board tmpfs work dir
under /tmp/gpu.lock, optionally with the userspace kits beside it. $1 is the work dir; results go in $1/out."""
import os
from . import builds
from .base import Job, JobFailed


class Custom(Job):
    kind = "custom"

    def resolve(self):
        if self.params.get("with_kits"):
            self.builds = builds.resolve_userspace(self)

    def execute(self):
        script = self.params.get("script")
        if not script:
            raise JobFailed("custom job without a script")
        self.prepare()
        if self.builds:
            builds.push(self, self.builds)
        p = os.path.join(self.dir, "custom.sh")
        with open(p, "w") as f:
            f.write("#!/bin/sh\nD=$1; . \"$D/env\" 2>/dev/null; . \"$D/common.sh\"; cd \"$D\"\n" + script + "\n")
        rc = self.run_detached("custom.sh", self.params.get("env", {}), int(self.params.get("max_minutes", 60)) * 60,
                               local=p)
        self.collect()
        self.result = {"rc": rc, "wear": self.wear, "verdict": "success" if rc == 0 else "failure"}
        self.cleanup_board()
