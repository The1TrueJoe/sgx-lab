"""smoke: module load/unload cycles with dmesg checks (the installed module)."""
import os
from .base import Job
from .. import inventory


class Smoke(Job):
    kind = "smoke"

    def execute(self):
        s = inventory.suite(self.b, "smoke")
        self.prepare()
        rc = self.run_detached(s.script, s.env(self, []), 1800)
        self.collect()
        p = os.path.join(self.dir, "board.log")
        log = open(p).read() if os.path.exists(p) else ""
        self.result = {"rc": rc, "wear": self.wear, "tail": log.splitlines()[-12:],
                       "verdict": "success" if rc == 0 and "STOP" not in log else "failure"}
        self.cleanup_board()
