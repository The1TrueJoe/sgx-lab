"""bench: interleaved base/candidate rounds (ABBA) of the board's metric suites, noise-aware verdicts."""
import os
from . import builds
from .base import Job, JobFailed
from .. import compare, inventory
from ..plugins.suites import parse_bench


class Bench(Job):
    kind = "bench"

    def __init__(self, row, b):
        super().__init__(row, b)
        self.quiet_wanted = True

    def suites(self):
        want = self.params.get("suites") or []
        s = [x for x in inventory.suites_of(self.b, "metrics") if x[0] in want or (not want and not x[1].opt_in)]
        if not s:
            raise JobFailed(f"{self.b['name']} has no metric suites")
        return s

    def resolve(self):
        roles = [x.conf["source"] for _, x in self.suites() if x.conf.get("source")]
        self.builds = builds.resolve_userspace(self, ("cand",) if self.params.get("history") else ("base", "cand"), roles=roles)

    def execute(self):
        suites = self.suites()
        self.wait_enrolled()
        self.check_rig(suites)
        self.prepare()
        builds.push(self, self.builds)
        self.stage_apps(suites)
        self.bp.release_gpu(self)
        self.phase("run-bench")
        hist = bool(self.params.get("history"))
        env = {"KITS": "cand" if hist else "base cand", "ROUNDS": self.params.get("rounds", 6), "SECS": self.params.get("secs", 5),
               "PARTS": " ".join(s.part for _, s in suites)}
        for _, s in suites:
            env.update(s.env(self, ["base", "cand"]))
        env.update(self.quiet_env)
        rc = self.run_detached("bench.sh", env, self.max_secs(4))
        self.collect()
        qf = os.path.join(self.dir, "out", "quiet.txt")
        if self.quiet_state.get("chrt"):
            self.quiet_state["chrt_applied"] = os.path.exists(qf)
        if hist:
            from .. import history
            p = history.record(self)
            url = None
            if p:
                try:
                    url = history.publish()
                except Exception as e:
                    from .. import db
                    db.gh_set("history-publish-pending", str(e)[:200])
                    self.log(f"history: publish failed (retried each poll): {e}", "warn")
            self.result = {"rc": rc, "history": p, "published": url, "quiet": self.quiet_state, "wear": self.wear,
                           "builds": self.params.get("builds", {}), "verdict": "success" if p and rc == 0 else "error"}
            self.cleanup_board()
            return
        lower = {m for _, s in suites for m in s.lower_better}
        from .. import history
        floors = {} if self.params.get("no_history_band") else history.noise_floors(self.b["core"], self.b["name"])
        metrics = compare.metrics(parse_bench(os.path.join(self.dir, "out")), lower,
                                  self.params.get("min_pct", 2.0), self.params.get("k", 3.0), floors=floors,
                                  floor_min_pct=self.params.get("floor_min_pct", 1.0))
        reg = [m for m, v in metrics.items() if v["verdict"] == "regression"]
        better = [m for m, v in metrics.items() if v["verdict"] == "improvement"]
        perf = compare.perf_verdict(metrics)
        self.result = {"rc": rc, "metrics": metrics, "regressions": reg, "improvements": better, "perf": perf,
                       "bands": "history" if floors else "job", "wear": self.wear,
                       "builds": self.params.get("builds", {}), "quiet": self.quiet_state,
                       "verdict": "error" if rc != 0 or not metrics else ("failure" if reg else "success")}
        self.cleanup_board()
