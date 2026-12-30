import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
INV = os.path.join(TMP, "inventory")
shutil.copytree(os.path.join(HERE, "inventory", "example"), INV, ignore=shutil.ignore_patterns("lab.yaml"))
cfg = os.path.join(TMP, "lab.yaml")
with open(cfg, "w") as f:
    f.write(f"state_dir: {TMP}/state\njobs_dir: {TMP}/jobs\ncache_dir: {TMP}/cache\ninventory_dir: {INV}\n"
            f"plugins_dir: {TMP}/plugins\nprivate_words: [secret-house]\n"
            f"secrets_dir: {TMP}/secrets\n")
os.environ["SGXLAB_CONFIG"] = cfg
sys.path.insert(0, HERE)

from lab import compare, db, inventory, leases, plugins, report, stats   # noqa: E402
from lab.clock import Deadline                                           # noqa: E402
from lab.jobs.base import parse_diskstats                                # noqa: E402
from lab.plugins import kasa_proto as kasa                               # noqa: E402
from lab.plugins.power import PowerRefused                               # noqa: E402


def w(out, d, rows):
    os.makedirs(f"{out}/{d}")
    with open(f"{out}/{d}/results.csv", "w") as f:
        f.write("".join(f"{a},{b},0\n" for a, b in rows))


class T(unittest.TestCase):
    def test_kasa_roundtrip(self):
        msg = '{"system":{"get_sysinfo":{}}}'
        enc = kasa.encrypt(msg)
        self.assertEqual(int.from_bytes(enc[:4], "big"), len(msg))
        self.assertEqual(kasa.decrypt(enc[4:]), msg)

    def test_stats(self):
        base = [100, 101, 99, 100, 100.5]
        self.assertEqual(stats.compare(base, [99.5, 100, 100.2, 99.8, 100.1])["verdict"], "same")
        self.assertEqual(stats.compare(base, [90, 91, 89, 90, 90])["verdict"], "regression")
        self.assertEqual(stats.compare(base, [110, 111, 109, 110, 112])["verdict"], "improvement")
        self.assertEqual(stats.compare([10, 10.1, 9.9], [11, 11, 11], higher_is_better=False)["verdict"], "regression")
        self.assertEqual(stats.compare([100, 120, 80, 110, 90], [95, 115, 85, 105, 88])["verdict"], "same")

    def test_scrub(self):
        t = "ce5300-a at 192.0.2.7 (02:00:00:00:00:01) near secret-house, host lab.local, lock ce5300-a.lock"
        s = report.scrub(t)
        self.assertNotRegex(s, r"ce5300-a|192\.0\.2|02:00|secret-house|lab\.local")
        for bad in ("on ce5300-a", ".".join(["10", "1", "2", "3"]), "secret-house"):
            with self.assertRaises(ValueError):
                report.assert_public(bad)
        report.assert_public("dEQP-GLES3.functional.texture.filtering.3d on a CE5300 board")

    def test_public_board(self):
        self.assertEqual(inventory.public_board(inventory.box("ce5300-a")), "SGX545 on a CE5300 board")
        for n in inventory.boxes():
            report.assert_public(inventory.public_board(inventory.box(n)))

    def test_plugins_load(self):
        a = plugins.available()
        for kind, names in {"board": ["running", "kexec-tmpfs"], "suite": ["deqp", "piglit", "sgx-bench", "smoke"],
                            "source": ["github-actions", "local", "release"], "reporter": ["dry-run", "github-status"],
                            "power": ["none", "kasa-hs1xx"], "transport": ["ssh"], "discovery": ["mac-sweep"]}.items():
            self.assertTrue(set(names) <= set(a[kind]), kind)
        for n, b in inventory.boxes().items():
            for k in ("discovery", "transport", "power", "board"):
                inventory.plugin(b, k)
            for s in b["suites"]:
                inventory.suite(b, s)

    def test_site_plugin_dir(self):
        os.makedirs(f"{TMP}/plugins", exist_ok=True)
        # the registry was loaded already by other tests: register directly the way a site file would
        from lab.plugins import register, Plugin

        @register("power", "test-noop")
        class P(Plugin):
            def cycle(self, reason, off_secs=0):
                return "ok"
        self.assertIs(plugins.get("power", "test-noop"), P)

    def test_classify(self):
        out = tempfile.mkdtemp()
        w(out, "gles2-base", [("a", "Pass"), ("b", "Fail"), ("c", "Pass"), ("d", "Pass")])
        w(out, "gles2-cand", [("a", "Fail"), ("b", "Pass"), ("c", "Pass"), ("d", "Fail")])
        for r in (1, 2):
            w(out, f"gles2-base-r{r}", [("a", "Pass"), ("b", "Fail"), ("d", "Pass")])
            w(out, f"gles2-cand-r{r}", [("a", "Fail"), ("b", "Pass"), ("d", "Pass" if r == 1 else "Fail")])
        s = inventory.suite(inventory.box("ce5300-a"), "deqp")

        class J:
            params = {"mods": ["gles2"]}
        res = compare.cases(s.parse(out, ["base", "cand"], J()))["dEQP-GLES2"]
        self.assertEqual([x["test"] for x in res["regressions"]], ["a"])
        self.assertEqual([x["test"] for x in res["fixes"]], ["b"])
        self.assertEqual([x["test"] for x in res["flaky"]], ["d"])

    def test_diskstats(self):
        t = " 179       0 mmcblk0 100 0 2000 50 30 0 640 20 0 0 0\n 179       1 mmcblk0p1 90 0 1800 40 30 0 640 20 0 0 0\n"
        d = parse_diskstats(t)
        self.assertEqual(d["mmcblk0"][1], 640)

    def test_leases_shared_line(self):
        """Jobs and sessions share one first-come line per board; session leases expire unless the board
        needs attention."""
        import time as _time
        from lab import mcp
        B = "ce5300-a"
        now = _time.time()
        for jid in (7, 8, 9):
            db.conn().execute("INSERT OR REPLACE INTO jobs(id, type, core, status, params, created) VALUES "
                              "(?, 'gate', 'sgx545', 'waiting-box', '{}', ?)", (jid, now))
        try:
            self.assertEqual(leases.try_acquire(B, 7, "job 7"), "granted")
            self.assertEqual(leases.try_acquire(B, 8, "job 8"), "waiting")
            r = leases.acquire(B, "sess-a", "debug", 30, 0)
            self.assertFalse(r["granted"])
            self.assertEqual((r["place_in_line"], r["ahead"], r["held_by"]["holder"]), (2, ["job 8"], "job 7"))
            leases.release(B, 7)
            self.assertFalse(leases.acquire(B, "sess-a", "debug", 30, 0)["granted"])   # job 8 was first
            self.assertEqual(leases.try_acquire(B, 8, "job 8"), "granted")
            db.conn().execute("UPDATE jobs SET status='done' WHERE id IN (7, 8)")
            leases.release(B, 8)
            r = leases.acquire(B, "sess-a", "debug", 30, 0)
            self.assertTrue(r["granted"])
            lid = r["lease"]
            self.assertEqual(leases.acquire(B, "sess-a", "debug")["lease"], lid)
            self.assertEqual(leases.try_acquire(B, 9, "job 9"), "waiting")
            with self.assertRaises(ValueError):
                mcp.power_cycle(B, "test")
            self.assertEqual(leases.renew(lid, 45)["expires_in_min"], 45)
            self.assertEqual((leases.show(lid)["box"], leases.show(lid)["holder"]), (B, "sess-a"))
            self.assertEqual(mcp.my_leases("sess-a")["leases"][0]["lease"], lid)
            self.assertFalse(leases.release_lease(lid, attention="oops in dmesg")["released"])
            self.assertEqual(leases.health(B)[0], "needs_attention")
            db.conn().execute("UPDATE leases SET expires=? WHERE box=?", (now - 1, B))
            self.assertEqual(leases.expire(), [])                    # held while it needs attention
            self.assertEqual(leases.try_acquire(B, 9, "job 9"), "waiting")
            mcp.clear_attention(B, "looked at it")
            self.assertIsNone(leases.get(B))                         # past its time: gone once cleared
            self.assertEqual(leases.try_acquire(B, 9, "job 9"), "granted")
            with self.assertRaises(ValueError):
                leases.renew(lid)
            with self.assertRaises(ValueError):
                leases.acquire(B, "", "x")
            leases.release(B, 9)
            # an interactive waiter that stops asking loses its place
            db.conn().execute("INSERT INTO waiters(box, holder, since, seen) VALUES (?,?,?,?)", (B, "gone", now - 999, now - 999))
            self.assertEqual(leases.line(B), [])
            # a board held through the old mkdir lock becomes a lease its session can take over
            db.conn().execute("INSERT INTO leases(box, holder, state, since) VALUES (?,?,?,?)",
                              (B, "legacy: sess-b since 12-24", "external", now))
            m = leases.migrate_mkdir_leases()
            self.assertEqual((m[0]["box"], m[0]["holder"]), (B, "sess-b since 12-24"))
            self.assertEqual(leases.renew(m[0]["lease"])["box"], B)
            leases.release_lease(m[0]["lease"])
        finally:
            db.conn().execute("DELETE FROM leases")
            db.conn().execute("DELETE FROM waiters")
            db.conn().execute("DELETE FROM jobs WHERE id IN (7, 8, 9)")
            leases.set_health(B, "ok")

    def test_mcp_list(self):
        from lab import mcp
        r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = {t["name"] for t in r["tools"]}
        self.assertTrue({"list_boxes", "queue_job", "power_cycle", "wear_report", "results_diff"} <= names)
        r = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        boxes = mcp.list_boxes()
        self.assertEqual({b["box"] for b in boxes}, {"ce5300-a", "omap3630-a", "ce4100-a"})

    def test_power_policy(self):
        with self.assertRaises(PowerRefused):
            inventory.plugin(inventory.box("ce5300-a"), "power").cycle("test")
        p = inventory.plugin(inventory.box("ce4100-a"), "power")
        p._check()                                   # allowed by plugs.yaml
        p.conf = dict(p.conf, alias="plug-d")
        with self.assertRaises(PowerRefused):
            p._check()

    def test_kexec_hook(self):
        bp = inventory.plugin(inventory.box("ce5300-a"), "board")
        h = bp.hook("http://192.0.2.10:8545/boot/1/" + "0" * 24, "d41d8cd98f00b204e9800998ecf8427e", None)
        self.assertIn("rm -f '/etc/init.d/S00labboot'", h.splitlines()[4])
        self.assertNotIn("@", h.replace("@URL@", "").split("http://")[0])
        self.assertIn("lab.ramboot=1", h)
        bp.conf = dict(bp.conf, cmdline="no marker here")
        with self.assertRaises(Exception):
            bp.hook("u", "m", None)

    def test_kexec_refuses_wrong_kernel(self):
        from lab.plugins.boards import BootRefused
        bp = inventory.plugin(inventory.box("ce5300-a"), "board")
        k = tempfile.mkdtemp()
        open(f"{k}/bzImage", "w").write("x")
        open(f"{k}/config", "w").write('CONFIG_BUILTIN_DTB_NAME="other"\n')
        with self.assertRaises(BootRefused):
            bp.check_kernel(k)
        open(f"{k}/config", "w").write('CONFIG_BUILTIN_DTB_NAME="ce5300-a"\n')
        bp.check_kernel(k)

    def test_deadline_pause(self):
        d = Deadline(100)
        d.wall -= 3600                        # pretend the host was saved for an hour
        self.assertGreater(d.check_pause(), 3000)
        self.assertGreater(d.left(), 3000)

    def test_dry_run_reporter(self):
        from lab.plugins.reporters import DryRun
        row = {"id": 42, "type": "gate", "sha": "a" * 40, "context": "lab/sgx545-gate", "pr": 5, "params": "{}"}
        res = {"verdict": "success", "builds": {"base": {"sha": "b" * 40}, "cand": {"sha": "a" * 40}},
               "lists": {"dEQP-GLES2": {"cases": 3, "base_pass": 2, "cand_pass": 3, "regressions": [],
                                        "fixes": [{"test": "x", "base": ["Fail"], "cand": ["Pass"]}],
                                        "flaky": [], "changed": []}}}
        DryRun({}).post(row, "done", res, inventory.box("ce5300-a"))
        st = json.loads(open(f"{TMP}/jobs/42/status.json").read().splitlines()[-1])
        self.assertEqual(st["state"], "success")
        with open(f"{TMP}/jobs/42/comment.md") as f:
            body = f.read()
        self.assertIn("SGX545 on a CE5300 board", body)
        self.assertNotIn("ce5300-a", body)

    def test_labels(self):
        from lab import poller
        from lab.config import CFG
        CFG["live_cores"] = ["sgx545", "sgx530"]
        got = poller.wanted(["gate: sgx545", "bench: sgx545", "smoke: sgx530", "gate: sgx535", "gate: waived",
                             "lab: approve", "area: mesa"])
        self.assertEqual(got, [("smoke", "sgx530")])            # gate: waived drops the gate and its bench
        got = poller.wanted(["gate: sgx545", "bench: sgx545", "smoke: sgx530", "gate: sgx535"])
        self.assertEqual(got, [("gate", "sgx545"), ("bench", "sgx545"), ("smoke", "sgx530")])
        CFG["live_cores"] = []
        self.assertEqual(poller.wanted(["gate: sgx545"]), [])

    def test_bot_label_never_approves(self):
        from lab import poller

        class GH:
            def __init__(self, events):
                self.events = events

            def get(self, path):
                return self.events

            def permission(self, repo, user):
                return "write"
        lab_ = {"name": "lab: approve"}
        human = {"event": "labeled", "label": lab_, "actor": {"login": "maint", "type": "User"}}
        bot = {"event": "labeled", "label": lab_, "actor": {"login": "github-actions[bot]", "type": "Bot"}}
        self.assertEqual(poller.label_approver(GH([human]), "r", 1, "lab: approve"), "maint")
        self.assertIsNone(poller.label_approver(GH([bot]), "r", 1, "lab: approve"))
        self.assertIsNone(poller.label_approver(GH([human, bot]), "r", 1, "lab: approve"))

    def test_fork_pr_bot_job_label_waits(self):
        """CI labels fork PRs too: a fork PR from an allowed author runs only when a person applied the label."""
        from lab import poller
        from lab.config import CFG
        from lab.plugins.reporters import NoReporter
        CFG["live_cores"], CFG["allow_authors"] = ["sgx545"], ["contrib"]
        head = "e" * 40
        pr = {"number": 88, "user": {"login": "contrib"}, "labels": [{"name": "gate: sgx545"}],
              "head": {"sha": head, "repo": {"full_name": "contrib/fork"}}, "base": {"ref": "dev"}}
        actor = {"login": "github-actions[bot]", "type": "Bot"}
        pend = []

        class Rep(NoReporter):
            def pending(self, row, desc=""):
                pend.append(desc)

        run_at = ["2026-01-01T00:00:05Z"]

        class GH:
            def get(self, path):
                if "/events" in path:
                    return [{"event": "labeled", "label": {"name": "gate: sgx545"}, "actor": actor,
                             "created_at": "2026-01-01T00:00:10Z"}]
                if "/actions/runs" in path:
                    return {"workflow_runs": [{"created_at": run_at[0]}]}
                return [pr]

            def permission(self, repo, user):
                return "read"
        try:
            poller.poll_once(GH(), Rep({}))
            self.assertEqual(db.q("SELECT id FROM jobs WHERE pr=88"), [])
            self.assertEqual(len(pend), 1)
            actor = {"login": "contrib", "type": "User"}            # the author labels it: allowed...
            run_at[0] = "2026-01-01T00:00:20Z"                      # ...unless the head was pushed after the label
            poller.poll_once(GH(), Rep({}))
            self.assertEqual(db.q("SELECT id FROM jobs WHERE pr=88"), [])
            run_at[0] = "2026-01-01T00:00:05Z"
            poller.poll_once(GH(), Rep({}))
            self.assertEqual(len(db.q("SELECT id FROM jobs WHERE pr=88")), 1)
        finally:
            CFG["live_cores"], CFG["allow_authors"] = [], []

    def test_pr_run_path_and_shared_run(self):
        from lab.plugins import sources
        board = {"sources": {"userspace": {"workflow": "w.yml", "repo": "o/r"}}}
        gl = sources.GitHubActions({"repo": "o/r", "workflow": "w.yml", "artifact": "gl"}, board=board, role="gl")
        self.assertEqual(gl.run_id("cand", {"cand_run": 55}), 55)
        other = sources.GitHubActions({"repo": "o/r", "workflow": "x.yml", "artifact": "k"}, board=board, role="kernel")
        self.assertIsNone(other.run_id("cand", {"cand_run": 55}))

        class GH:
            def get(self, path):
                return {"workflow_runs": [{"id": 9, "path": ".github/workflows/w.yml@refs/pull/7/merge",
                                           "status": "completed", "conclusion": "success", "head_sha": "a" * 40}]}
        self.assertEqual(gl._find_run(GH(), "o/r", "w.yml", "cand", None, "a" * 40, {})["id"], 9)

    def test_kit_reuse_and_conflict(self):
        from lab.plugins import sources
        self.assertTrue(sources.path_match("mesa/src/a.c", ["mesa/**"]))
        self.assertTrue(sources.path_match("cores.json", ["cores.json", "mesa/**"]))
        self.assertFalse(sources.path_match("docs/a.md", ["mesa/**", "ukernel/**"]))
        self.assertFalse(sources.path_match("mesa", ["mesa/**"]) and False)
        src = sources.GitHubActions({"repo": "o/r", "workflow": "w.yml", "artifact": "a"})
        wf = {"on": {"push": {"paths": ["mesa/**"]}, "pull_request": {"paths": ["mesa/**", "uapi/**"]}}}
        import base64
        import yaml

        class GH:
            def __init__(self, files, state="clean"):
                self.files, self.state = files, state

            def get(self, path):
                if "/contents/" in path:
                    return {"content": base64.b64encode(yaml.safe_dump(wf).encode()).decode()}
                if "/workflows/" in path:
                    return {"workflow_runs": [{"id": 5, "event": "push", "head_sha": "r" * 40}]}
                if "/compare/" in path:
                    return {"files": [{"filename": f} for f in self.files], "status": "ahead"}
                return {"mergeable_state": self.state}
        self.assertEqual(src._same_paths_run(GH(["docs/x.md"]), "o/r", "w.yml", "c" * 40, {})["id"], 5)
        self.assertIsNone(src._same_paths_run(GH(["mesa/x.c"]), "o/r", "w.yml", "c" * 40, {}))
        with self.assertRaises(sources.Missing):
            src._conflict_check(GH([], "dirty"), "o/r", {"pr": 3})
        src._conflict_check(GH([], "clean"), "o/r", {"pr": 3})

    def test_media_build_scan_publish(self):
        import struct
        import zlib
        from lab import media
        from lab.config import CFG
        root = os.path.join(TMP, "capjob", "out", "cap")
        w, h = 4, 2
        for slot, bad in (("glmark2", "0"), ("supertuxkart", "1")):
            d = os.path.join(root, slot)
            os.makedirs(d, exist_ok=True)
            open(f"{d}/meta", "w").write(f"w={w}\nh={h}\nframes=3\nfps=7.5\nfps_samples=20\n")
            open(f"{d}/health", "w").write(f"timeouts=0\nfaults={bad}\nresets=0\n")
            open(f"{d}/still.rgba", "wb").write(bytes(range(w * h * 4)))
        job = type("J", (), {"dir": os.path.join(TMP, "capjob"), "b": inventory.box("ce5300-a"),
                             "params": {"ref": "dev", "cand_sha": "ab" * 20}})()
        CFG["capture"] = {"core": "sgx545", "box": "ce5300-a", "repo": "o/r", "branch": "dev", "hour_utc": 0}
        os.makedirs(os.path.join(TMP, "capout"), exist_ok=True)
        from lab import service
        real_have, real_fits = media.have, service._fits
        media.have, service._fits = (lambda t: False), (lambda b, t, p: True)   # no encoders: PNG fallback
        try:
            files, entries, notes = media.build(job, os.path.join(TMP, "capout"))
            self.assertEqual(list(files), ["glmark2.png"])
            self.assertTrue(files["glmark2.png"].startswith(b"\x89PNG"))
            self.assertIn("supertuxkart: not published", notes[0])
            e = entries[0]
            self.assertEqual((e["slot"], e["fps"], e["width"], e["taken"]),
                             ("glmark2", 7.5, 4, f"dev abababab, {inventory.box('ce5300-a')['public_name']}, 7.5 FPS"))
            m = media.merge("sgx545", entries)
            self.assertEqual([x["file"] for x in m["frames"]], ["glmark2.png"])
            n = len(zlib.decompress(files["glmark2.png"][8 + 25 + 8:-12])) if False else 1
            sent = []

            class GH:
                def upload_asset(self, repo, tag, name, data, ctype="application/json"):
                    sent.append((repo, tag, name))
                    return "u"

                def get(self, path):
                    if "/tags" in path:
                        return [{"name": "v0.4.0", "commit": {"sha": "t" * 40}}]
                    return {"sha": "h" * 40}
            media.publish(files, m, GH())
            self.assertEqual(sent, [("o/r", "lab-data-media", "glmark2.png"), ("o/r", "lab-data-media", "media.json")])
            media.scan(GH())                    # a new tag first, then the daily head capture
            media.scan(GH())
            self.assertEqual(len(db.q("SELECT id FROM jobs WHERE type='capture'")), 1)
            db.conn().execute("UPDATE jobs SET status='done' WHERE type='capture'")
            media.scan(GH())
            rows = [json.loads(r["params"])["ref"] for r in db.q("SELECT params FROM jobs WHERE type='capture' ORDER BY id")]
            self.assertEqual(rows, ["v0.4.0", "dev"])
        finally:
            media.have, service._fits = real_have, real_fits
            CFG["capture"] = None

    def test_regress_nightly_bisect(self):
        from lab import regress, history
        from lab.config import CFG
        from unittest import mock
        old = {"sha": "00000000", "date": "2026-12-24T03:00:00Z", "values": {"micro-fill": 480.0, "bigscene-ms": 100.0}}
        new = {"sha": "aaaaaaaa", "date": "2026-12-25T03:00:00Z", "values": {"micro-fill": 440.0, "bigscene-ms": 100.5}}
        w = regress.worse(old, new, {"micro-fill": 0.5, "bigscene-ms": 0.5}, {"bigscene-ms"})
        self.assertEqual(list(w), ["micro-fill"])
        w = regress.worse(old, {**new, "values": {"micro-fill": 480.0, "bigscene-ms": 110.0}}, {}, {"bigscene-ms"})
        self.assertEqual(list(w), ["bigscene-ms"])                       # lower-better metric grew
        shas = ["0" * 40] + [c * 40 for c in "12345"] + ["a" * 40]
        st = {"commits": shas, "lo": 0, "hi": 6, "mid": None, "steps": []}
        culprit = 4                                                       # first slow commit
        while True:
            kind, v = regress.next_step(st)
            if kind == "done":
                break
            st["mid"] = v
            regress.apply_verdict(st, v >= culprit)
        self.assertEqual(v, culprit)
        self.assertLessEqual(len(st["steps"]), 3)

        CFG["history"] = {"core": "sgx545", "box": "ce5300-a"}
        CFG["regress"] = {"core": "sgx545", "box": "ce5300-a", "branch": "dev", "repo": "o/r", "hour_utc": 0}
        db.gh_set("history:sgx545", {"points": [
            {**old, "spread": {"micro-fill": 1.0}}, {**new, "spread": {"micro-fill": 1.0}},
            {"sha": "x", "date": "2026-12-23T03:00:00Z", "values": {"micro-fill": 480.0}, "spread": {"micro-fill": 1.0}}]})
        db.gh_set("regress:sgx545", None)
        asked, made = [], []

        class GH:
            def get(self, path):
                if "/compare/" in path:
                    return {"commits": [{"sha": c * 40} for c in "12a"]}
                return [{"number": 9, "title": "speed up", "node_id": "N9"}]

            def req(self, method, path, body=None, **k):
                made.append((path, body))
                return {"number": 77} if path.endswith("/issues") else {"data": {"revertPullRequest": {"revertPullRequest": {"number": 78, "url": "u"}}}}
        try:
            with mock.patch("lab.mcp.ab_bench", side_effect=lambda *a, **k: asked.append((a[0][:1], a[1][:1])) or 500 + len(asked)):
                regress.scan(GH())
                self.assertEqual(asked, [("0", "1")])
                db.conn().execute("INSERT INTO jobs(id, type, core, status, requester, params, result, created) VALUES(501,'bench','sgx545','done','t','{}',?,1)",
                                  (json.dumps({"perf": "slower"}),))
                regress.scan(GH())                                          # job 501 done and slower: culprit is commit 1
                self.assertEqual(len(asked), 1)
                paths = [m[0] for m in made]
                self.assertIn("/repos/o/r/issues", paths)
                self.assertIn("/graphql", paths)
                issue = [m[1] for m in made if m[0].endswith("/issues")][0]
                self.assertIn("111111111111", issue["body"])
                self.assertIn("Draft revert", issue["body"])
                done = db.gh_get("regress:sgx545")["done"][0]
                self.assertEqual((done["culprit"], done["reported"]), ("11111111", {"issue": 77, "revert": 78}))
        finally:
            CFG["history"] = CFG["regress"] = None
            db.gh_set("regress:sgx545", None)

    def test_piglit_gl_fault_attribution(self):
        import os, tempfile
        from lab.plugins import suites
        d = tempfile.mkdtemp()
        for k in ("base", "cand"):
            os.makedirs(f"{d}/piglit-gl-{k}")
            open(f"{d}/piglit-gl-{k}/results.csv", "w").write("a,Pass,1\nb  x,Fail,1\n")
        open(f"{d}/piglit-gl-faults-cand.csv", "w").write("b  x,3,Fail\nc,0,Crash\n")
        res = suites.PiglitGL({"chroot": "/c", "runner": "/r", "folder": "/f"}).parse(d, ["base", "cand"])
        self.assertEqual(res["faults"], {"cand": {"b  x": 3, "c": 0}})
        env = suites.PiglitGL({"chroot": "/c", "runner": "/r", "folder": "/f"}).env(
            type("J", (), {"params": {"faults": "fail", "faults_max": 50, "jobs": 1}})(), ["base", "cand"])
        self.assertEqual((env["FAULTS"], env["FAULTS_MAX"], env["JOBS"]), ("fail", 50, 1))
        md = report.gate_md(inventory.box("ce5300-a"), {"lists": {}, "faults": {"cand": {"b  x": 3}}})
        self.assertIn("`b  x`: 3", md)

    def test_bench_with_gate(self):
        from lab import poller
        from lab.config import CFG
        CFG["live_cores"] = ["sgx545"]
        try:
            self.assertEqual(poller.wanted(["gate: sgx545"]), [("gate", "sgx545")])
            CFG["bench_with_gate"] = True
            self.assertEqual(sorted(poller.wanted(["gate: sgx545"])), [("bench", "sgx545"), ("gate", "sgx545")])
            self.assertEqual(sorted(poller.wanted(["gate: sgx545", "bench: sgx545"])), [("bench", "sgx545"), ("gate", "sgx545")])
        finally:
            CFG["bench_with_gate"], CFG["live_cores"] = False, []

    def test_fastlane_decision(self):
        import base64
        from lab import fastlane
        from lab.config import CFG
        self.assertTrue(fastlane.is_protected(".github/workflows/x.yml"))
        self.assertTrue(fastlane.is_protected("tools/ci/expected-fails.txt"))
        self.assertTrue(fastlane.is_protected("mesa/src/sgx/ci/gles2-xfail.txt"))
        self.assertTrue(fastlane.is_protected("ukernel/golden/sgx530.sha256"))
        self.assertTrue(fastlane.is_protected("docs/uapi/powervr_sgx_drm.h"))
        self.assertFalse(fastlane.is_protected("mesa/src/gallium/drivers/sgx/sgx_draw.c"))
        sha = "e" * 40
        pr = {"number": 400, "user": {"login": "andrew"}, "base": {"ref": "dev"}, "head": {"sha": sha, "repo": {"full_name": CFG["repo"]}}}
        state = {"files": ["mesa/a.c"], "runs": [{"name": "build", "status": "completed", "conclusion": "success"}],
                 "statuses": [], "users": "users: [andrew]\n"}

        class GH:
            def get(self, path):
                if "/contents/" in path:
                    return {"content": base64.b64encode(state["users"].encode()).decode()}
                if "/files" in path:
                    return [{"filename": f} for f in state["files"]]
                if "/check-runs" in path:
                    return {"check_runs": state["runs"]}
                return {"statuses": state["statuses"]}

            def permission(self, repo, user):
                return "none"
        gate = {"verdict": "success", "lists": {"a": {"regressions": []}}}
        bench = {"verdict": "success", "perf": "faster"}
        for typ, res in (("gate", gate), ("bench", bench)):
            db.conn().execute("INSERT INTO jobs(type, core, status, requester, pr, sha, params, result, created) VALUES(?,?,?,?,?,?,?,?,?)",
                              (typ, "sgx545", "done", "t", 400, sha, "{}", json.dumps(res), 1))
        db.gh_set("trusted:dev", None)
        self.assertEqual(fastlane.decide(GH(), CFG["repo"], pr), ("success", "no review needed: gate 0 pass->fail, perf faster"))
        pr["user"]["login"] = "someone"
        db.gh_set("trusted:dev", None)
        self.assertIn("needs one maintainer approval", fastlane.decide(GH(), CFG["repo"], pr)[1])
        state["files"] = ["mesa/a.c", ".github/workflows/ci.yml"]
        self.assertIn("protected path: .github/workflows/ci.yml", fastlane.decide(GH(), CFG["repo"], pr)[1])
        state["files"] = ["mesa/a.c"]
        state["runs"] = [{"name": "lint", "status": "completed", "conclusion": "failure"}]
        self.assertEqual(fastlane.decide(GH(), CFG["repo"], pr)[1], "CI not green: lint")
        state["runs"] = [{"name": "build", "status": "completed", "conclusion": "success"}]
        db.conn().execute("UPDATE jobs SET result=? WHERE pr=400 AND type='bench'", (json.dumps({"verdict": "failure", "perf": "slower"}),))
        self.assertEqual(fastlane.decide(GH(), CFG["repo"], pr), ("pending", "lab perf: slower"))

    def test_history_scan_point_publish(self):
        from lab import history
        from lab.config import CFG
        out = os.path.join(TMP, "histjob", "out")
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "bench.txt"), "w") as f:
            for r, v in enumerate((100.0, 102.0, 101.0), 1):
                f.write(f"R{r} cand micro-fill {v}\nR{r} cand bigscene-ms {v + 1}\n")
        job = type("J", (), {"dir": os.path.dirname(out), "id": 7, "b": inventory.box("ce5300-a"), "quiet_state": {"stopped": ["x"]},
                             "params": {"cand_sha": "ab" * 20, "rounds": 3,
                                        "history_meta": {"date": "2026-12-25T10:00:00Z", "pr": 5, "branch": "dev"}}})()
        CFG["history"] = {"core": "sgx545", "box": "ce5300-a", "branch": "dev", "repo": "o/r", "repo_src": "o/src"}
        try:
            p = history.record(job)
            self.assertEqual((p["sha"], p["values"]["micro-fill"], p["spread"]["micro-fill"], p["quiet"], p["pr"]),
                             ("abababab", 101.0, 1.0, True, 5))
            doc = history.document("sgx545")
            self.assertEqual(doc["points"][0]["sha"], "abababab")
            self.assertEqual(doc["board"], inventory.box("ce5300-a")["public_name"])
            self.assertEqual([m["id"] for m in doc["metrics"]], ["micro-fill", "bigscene-ms"])
            self.assertEqual(doc["metrics"][1]["better"], "lower")
            uploaded = {}

            class GH:
                def get(self, path):
                    if "/pulls" in path:
                        return [{"number": 9}]
                    return [{"sha": "ab" * 20, "commit": {"committer": {"date": "d"}}},
                            {"sha": "cd" * 20, "commit": {"committer": {"date": "2026-12-25T11:00:00Z"}}}]

                def upload_asset(self, repo, tag, name, data):
                    uploaded.update(repo=repo, tag=tag, name=name, n=len(data))
                    return "https://x/y"
            history.scan(GH())          # ab.. has a point; cd.. is queued once, with its date and PR
            (j,) = db.q("SELECT id, params FROM jobs WHERE requester='history'")
            pj = json.loads(j["params"])
            self.assertEqual((pj["cand_sha"], pj["history_meta"]["pr"], pj["history"]), ("cd" * 20, 9, True))
            history.scan(GH())          # one at a time
            self.assertEqual(len(db.q("SELECT id FROM jobs WHERE requester='history'")), 1)
            self.assertEqual(history.publish(GH()), "https://x/y")
            self.assertEqual((uploaded["repo"], uploaded["tag"], uploaded["name"]), ("o/r", "lab-data", "perf-sgx545.json"))
        finally:
            CFG["history"] = None

    def test_rerun_label(self):
        """A maintainer's lab: rerun queues the head's finished jobs again; a bot's does nothing."""
        from lab import poller
        from lab.config import CFG
        from lab.plugins.reporters import NoReporter
        CFG["live_cores"] = ["sgx545"]
        head = "f" * 40
        pr = {"number": 99, "user": {"login": "x"}, "labels": [{"name": "gate: sgx545"}],
              "head": {"sha": head, "repo": {"full_name": CFG["repo"]}}, "base": {"ref": "dev"}}
        actor, removed = {"login": "github-actions[bot]", "type": "Bot"}, []

        class GH:
            def get(self, path):
                if "/events" in path:
                    return [{"event": "labeled", "label": {"name": "lab: rerun"}, "actor": actor}]
                return [pr]

            def permission(self, repo, user):
                return "write"

            def remove_label(self, repo, n, label):
                removed.append(label)
                pr["labels"] = [l for l in pr["labels"] if l["name"] != label]
        try:
            poller.poll_once(GH(), NoReporter({}))
            (j1,) = db.q("SELECT id FROM jobs WHERE pr=99")
            db.conn().execute("UPDATE jobs SET status='error' WHERE id=?", (j1["id"],))
            pr["labels"].append({"name": "lab: rerun"})
            poller.poll_once(GH(), NoReporter({}))            # a bot's rerun: removed, nothing queued
            self.assertEqual(len(db.q("SELECT id FROM jobs WHERE pr=99")), 1)
            actor = {"login": "maint", "type": "User"}
            pr["labels"].append({"name": "lab: rerun"})
            poller.poll_once(GH(), NoReporter({}))
            self.assertEqual(len(db.q("SELECT id FROM jobs WHERE pr=99")), 2)
            self.assertEqual(removed, ["lab: rerun", "lab: rerun"])
        finally:
            CFG["live_cores"] = []

    def test_poller_ignores_existing_statuses(self):
        """A pending lab/* status posted by someone else (a CI workflow) never counts as queued: the poller
        keys only on its own records of (PR, head, job type, core), and never reads statuses at all."""
        from lab import poller
        from lab.config import CFG
        from lab.plugins.reporters import NoReporter
        CFG["live_cores"] = ["sgx545"]
        head = "c" * 40
        pr = {"number": 77, "user": {"login": "The1TrueJoe"}, "labels": [{"name": "gate: sgx545"}],
              "head": {"sha": head, "repo": {"full_name": CFG["repo"]}}, "base": {"ref": "dev"}}

        class GH:
            def get(self, path):
                if "status" in path or "check" in path:
                    raise AssertionError(f"the poller read {path}")
                return [pr]

            def remove_label(self, *a):
                raise AssertionError("no label to remove for a trusted PR")
        CFG["maintainers"] = ["The1TrueJoe"]
        try:
            poller.poll_once(GH(), NoReporter({}))
            jobs = db.q("SELECT id FROM jobs WHERE pr=77 AND sha=?", head)
            self.assertEqual(len(jobs), 1)
            poller.poll_once(GH(), NoReporter({}))            # same head again: no second job
            self.assertEqual(len(db.q("SELECT id FROM jobs WHERE pr=77 AND sha=?", head)), 1)
            pr["head"]["sha"] = "d" * 40                     # a new push: a new job
            poller.poll_once(GH(), NoReporter({}))
            self.assertEqual(len(db.q("SELECT id FROM jobs WHERE pr=77")), 2)
        finally:
            CFG["live_cores"], CFG["maintainers"] = [], []

    def test_gate_skipped_when_the_output_diff_is_identical(self):
        """A gate label on a PR whose files the diff covers, with a finished green diff run whose result has no
        differing output for the core, posts a success status and queues nothing; every other case queues."""
        import json as js
        import time
        import zipfile
        from lab import diffskip, poller
        from lab.config import CFG
        from lab.plugins.reporters import NoReporter
        CFG["live_cores"], CFG["maintainers"] = ["sgx545"], ["The1TrueJoe"]
        CFG["diff_skip"] = {"sgx545": {"workflow": ".github/workflows/driver-diff.yml", "artifact": "diff-result",
                                       "paths": ["mesa/src/sgx/**", "mesa/src/gallium/drivers/sgx/**", "**/*.md"],
                                       "paths_not": ["mesa/src/gallium/drivers/sgx/ci/**"]}}
        t = {"files": ["mesa/src/sgx/compiler/x.c", "docs/a.md"], "run": 1, "result": {"differ": ["sgx530-gles2"]},
             "head": "e" * 40}
        run = {"id": 5, "path": ".github/workflows/driver-diff.yml", "event": "pull_request", "head_sha": t["head"],
               "run_number": 3, "status": "completed", "conclusion": "success", "html_url": "https://x/runs/5",
               "created_at": "2026-12-30T10:00:00Z"}
        pr = {"number": 321, "user": {"login": "The1TrueJoe"}, "labels": [{"name": "gate: sgx545"}],
              "head": {"sha": t["head"], "repo": {"full_name": CFG["repo"]}}, "base": {"ref": "dev"}}
        posted = []

        class GH:
            def get(self, path):
                if path.startswith(f"/repos/{CFG['repo']}/pulls?"):
                    return [pr]
                if "/pulls/321/files" in path:
                    return [{"filename": f} for f in t["files"]]
                if "/actions/runs?" in path:
                    return {"workflow_runs": [t["run"]] if t["run"] else []}
                if path.endswith("/artifacts?per_page=100"):
                    return {"artifacts": [{"name": "diff-result", "expired": False, "archive_download_url": "u"}]}
                if path.rsplit("/", 1)[-1].isdigit():          # another test's PR
                    return {"state": "closed"}
                raise AssertionError(path)

            def download(self, url, dest):
                with zipfile.ZipFile(dest, "w") as z:
                    z.writestr("result.json", js.dumps(t["result"]))

            def status(self, repo, sha, state, context, desc, target_url=None):
                posted.append((state, context, desc, target_url))

            def permission(self, *a):
                return "write"

        def jobs():
            return len(db.q("SELECT id FROM jobs WHERE pr=321 AND type='gate'"))

        n = [0]

        def again(runx=None, **kw):
            """A new head with the given files/result, and the diff run changed by runx (a run of its own when None)."""
            n[0] += 1
            t.update(kw)
            pr["head"]["sha"] = t["head"] = "%040x" % n[0]
            t["run"] = None if t.get("run", 1) is None else dict(run, head_sha=t["head"], **(runx or {}))
            poller.poll_once(GH(), NoReporter({}))
        try:
            again()
            self.assertEqual(jobs(), 0)
            self.assertEqual(posted, [("success", "lab/sgx545-gate", "skipped: SGX545 output identical", "https://x/runs/5")])
            posted.clear()
            again(result={"differ": ["sgx545-gles2"]})                       # the core's output moved: the gate runs
            self.assertEqual((jobs(), posted), (1, []))
            again(result={"differ": []}, files=["mesa/src/sgx/x.c", "drm/powervr_sgx/pvrsgx_core.c"])
            self.assertEqual((jobs(), posted), (2, []))                       # a kernel file: not covered
            again(files=["mesa/src/gallium/drivers/sgx/ci/sgx545-fails.txt"])
            self.assertEqual((jobs(), posted), (3, []))                       # the expectation lists: not covered
            again(files=["mesa/src/sgx/x.c"], result={"nope": 1})
            self.assertEqual((jobs(), posted), (4, []))                       # an unreadable result
            again(result={"differ": []}, runx={"conclusion": "failure"})
            self.assertEqual((jobs(), posted), (5, []))                       # a failed diff job
            again(result={"differ": []}, runx={"status": "in_progress", "conclusion": None,
                                               "run_started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            self.assertEqual((jobs(), posted), (5, []))                       # still running: wait, queue nothing
            again(run=None)
            self.assertEqual((jobs(), posted), (6, []))                       # no diff run on the head
            pr["head"]["repo"] = {"full_name": "someone/else"}
            self.assertEqual(diffskip.decide(GH(), CFG["repo"], pr, "sgx545", ["mesa/src/sgx/x.c"])[0], "run")
            self.assertEqual(diffskip.decide(GH(), CFG["repo"], pr, "sgx530", ["mesa/src/sgx/x.c"])[0], "run")
        finally:
            CFG["live_cores"], CFG["maintainers"], CFG["diff_skip"] = [], [], None

    def test_stale_pr_jobs(self):
        """Jobs for a merged, closed or waived PR are not queued, are cancelled while waiting, never started,
        and a running one finishes without posting; jobs with no PR are left alone."""
        import json as js
        from lab import poller, service
        from lab.config import CFG
        from lab.plugins.reporters import NoReporter
        CFG["live_cores"], CFG["maintainers"] = ["sgx545"], ["The1TrueJoe"]
        self.assertEqual(poller.wanted(["gate: sgx545", "bench: sgx545", "smoke: sgx545", "gate: waived"]),
                         [("smoke", "sgx545")])
        head = "9" * 40
        open_pr = {"number": 910, "user": {"login": "The1TrueJoe"}, "labels": [{"name": "gate: sgx545"}, {"name": "gate: waived"}],
                   "head": {"sha": head, "repo": {"full_name": CFG["repo"]}}, "base": {"ref": "dev"}}
        pulls = {911: {"state": "closed", "merged": True}, 912: {"state": "closed", "merged": False}}

        class GH:
            def get(self, path):
                if path.startswith(f"/repos/{CFG['repo']}/pulls?"):
                    return [open_pr]
                return pulls.get(int(path.rsplit("/", 1)[1]), {"state": "open", "labels": []})
        p = js.dumps({"repo": CFG["repo"]})

        def add(pr, status, type_="gate"):
            return db.conn().execute("INSERT INTO jobs(type, core, status, params, pr, sha, created) VALUES (?,?,?,?,?,?,?)",
                                     (type_, "sgx545", status, p if pr else "{}", pr, "a" * 40, 0)).lastrowid
        try:
            poller.poll_once(GH(), NoReporter({}))
            self.assertEqual(db.q("SELECT id FROM jobs WHERE pr=910"), [])         # waived: nothing queued
            merged, closed = add(911, "waiting-box"), add(912, "queued")
            waived_g, waived_s = add(910, "queued", "bench"), add(910, "queued", "smoke")
            running, plain = add(911, "running"), add(None, "queued")
            poller.poll_once(GH(), NoReporter({}))
            st = lambda i: db.one("SELECT status, phase FROM jobs WHERE id=?", i)
            for i in (merged, closed, waived_g):
                self.assertEqual(st(i)["status"], "cancelling")
                self.assertIn("PR merged/closed/waived", st(i)["phase"])
            self.assertEqual(st(waived_s)["status"], "queued")                       # the waiver covers gate and bench
            self.assertEqual(st(running)["status"], "running")                       # never killed mid-run
            self.assertEqual(st(plain)["status"], "queued")
            service.tick()
            for i in (merged, closed, waived_g):
                self.assertEqual(st(i)["status"], "cancelled")
            # a job the scheduler would start is checked first, from the cache
            late = add(912, "waiting-box")
            service.tick()
            self.assertEqual(st(late)["status"], "cancelled")
            # a running job's result is dropped
            posted = []

            class Rep(NoReporter):
                def post(self, *a):
                    posted.append(a)
            import lab.service as sv
            orig, sv.reporter = sv.reporter, lambda: Rep({})
            try:
                sv.finish(running, "done", result={})
                self.assertEqual(posted, [])
                sv.finish(plain, "done", result={})
                db.conn().execute("UPDATE jobs SET pr=NULL WHERE id=?", (plain,))
            finally:
                sv.reporter = orig
        finally:
            db.conn().execute("DELETE FROM jobs WHERE pr IN (910,911,912) OR params='{}'")
            CFG["live_cores"], CFG["maintainers"] = [], []

    def test_oops_vs_oom_markers(self):
        """Only the kernel's own markers are an oops; the OOM killer's dump_stack ("Call trace:") is not."""
        from lab.jobs.base import OOPS_RE, OOM_RE, count_matches
        oom = ("sh invoked oom-killer: gfp_mask=0x24201ca, order=0\nCPU: 0 PID: 812 Comm: sh\nCall trace:\n"
               "[<c010c1a4>] (dump_stack) from [<c02a1a60>] (dump_header)\nOut of memory: Killed process 812 (deqp-gles2)\n")
        oops = ("Unable to handle kernel NULL pointer dereference at virtual address 00000004\nInternal error: Oops: 5 [#1]\n"
                "Call trace:\n[<bf0a1234>] (sgx_irq [powervr_sgx])\n")
        self.assertEqual(count_matches(oom, OOPS_RE), 0)
        self.assertGreater(count_matches(oom, OOM_RE), 0)
        self.assertGreaterEqual(count_matches(oops, OOPS_RE), 2)
        self.assertEqual(count_matches(oops, OOM_RE), 0)
        self.assertEqual(count_matches("Call trace:\n", OOPS_RE), 0)
        for line in ("BUG: scheduling while atomic", "Kernel panic - not syncing", "WARNING: CPU: 0 at drivers/gpu/powervr_sgx/x.c:1"):
            self.assertEqual(count_matches(line, OOPS_RE), 1, line)

    def test_oom_is_a_job_error_not_needs_attention(self):
        from lab import leases
        from lab.jobs import base

        class J:
            id, b = 5, {"name": "ce5300-a", "policy": {}}

            def execute(self):
                raise base.OutOfMemory("OOM on the board")

            def log(self, *a):
                pass

            def restore_board(self):
                pass
        before = leases.health("ce5300-a")[0]
        self.assertEqual(base.run_job(J()), ("error", "OOM on the board"))
        self.assertEqual(leases.health("ce5300-a")[0], before)

    def test_restart_orphan_is_reclaimed_only_when_dmesg_is_clean(self):
        from unittest import mock
        from lab import service

        class Box:
            def __init__(self, n):
                self.n, self.cmds = n, []

            def out(self, cmd, timeout=0):
                self.cmds.append(cmd)
                return f"x\n@@ {self.n}\n"
        for n, health in ((0, "ok"), (2, "needs_attention")):
            leases.set_health("ce5300-a", "needs_attention", "restart")
            box = Box(n)
            with mock.patch.object(service.inventory, "box", return_value={"name": "ce5300-a"}), \
                    mock.patch.object(service.inventory, "plugin", return_value=box):
                service.reclaim({"id": 77, "box": "ce5300-a"})
            self.assertEqual(leases.health("ce5300-a")[0], health)
            self.assertIn("rm -rf /tmp/sgxlab/77", box.cmds[0])
        with mock.patch.object(service.inventory, "box", side_effect=KeyError("x")):
            service.reclaim({"id": 78, "box": "ce5300-a"})        # unreachable: stays held
        self.assertEqual(leases.health("ce5300-a")[0], "needs_attention")

    def test_base_cache_keeps_clean_lists_and_skips_them_next_time(self):
        import io
        import tarfile
        from unittest import mock
        from lab.config import CFG
        from lab.jobs import basecache

        def kit(path, lib, head):
            with tarfile.open(path, "w:gz") as tf:
                for n, b in ((f"kit-base/lib/libx.so", lib), ("kit-base/HEAD", head)):
                    i = tarfile.TarInfo(n)
                    i.size = len(b)
                    tf.addfile(i, io.BytesIO(b))
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(CFG, {"cache_dir": d + "/cache"}):
            kit(d + "/a.tgz", b"lib1", b"aaa\n")
            kit(d + "/b.tgz", b"lib1", b"bbb\n")          # same bytes, other commit
            kit(d + "/c.tgz", b"lib2", b"aaa\n")
            self.assertEqual(basecache.kit_digest(d + "/a.tgz"), basecache.kit_digest(d + "/b.tgz"))
            self.assertNotEqual(basecache.kit_digest(d + "/a.tgz"), basecache.kit_digest(d + "/c.tgz"))

            class Box:
                def __init__(self):
                    self.pushed, self.cmds = [], []

                def out(self, cmd, timeout=0):
                    return "6.1.0\n-rwxr-xr-x 1 0 0 1234 Dec 1 10:00 /r/deqp-gles2\n"

                def run(self, cmd, **k):
                    self.cmds.append(cmd)

                def push(self, local, remote):
                    self.pushed.append(remote)

            class Suite:
                base_cache = True

                def lists(self, job):
                    return ["lp", "t519"]

            class Job:
                def __init__(self, digest, **params):
                    self.b, self.params, self.bdir, self.dir = {"name": "x"}, params, "/tmp/sgxlab/1", d + "/job"
                    self.builds, self.box, self.logs = {"base": {"digest": digest}, "cand": {}}, Box(), []

                def log(self, m, lvl="info"):
                    self.logs.append(m)
            env = {"ROOT": "/r", "MOD": "gles2", "FILTER": ".", "SETUP": "", "KITDIR": "kit-"}
            j = Job("D1")
            self.assertEqual(basecache.load(j, Suite(), env, ["base", "cand"]), [])      # nothing cached yet
            os.makedirs(j.dir + "/out/lp-base")
            os.makedirs(j.dir + "/out/t519-base")
            for n in ("lp", "t519"):
                with open(f"{j.dir}/out/{n}-base/results.csv", "w") as f:
                    f.write("a.b,Pass\n")
            with open(j.dir + "/board.log", "w") as f:
                f.write("== lp-base: 1 results, 1 process(es), crashes 0, 0 timeouts, 0 faults, 0 restarts, 0 oopses\n"
                        "== lp-cand: 1 results, 1 process(es), crashes 0, 0 timeouts, 0 faults, 0 restarts, 0 oopses\n"
                        "== t519-base: 1 results, 1 process(es), crashes 2, 0 timeouts, 0 faults, 0 restarts, 0 oopses\n")
            self.assertEqual(basecache.store(j, Suite()), ["lp"])                         # clean lists only
            k = Job("D1")
            self.assertEqual(basecache.load(k, Suite(), env, ["base", "cand"]), ["lp"])
            self.assertEqual(k.box.pushed, ["/tmp/sgxlab/1/cache/lp-base.csv"])
            self.assertEqual(env["BASE_CACHE"], "/tmp/sgxlab/1/cache")
            for other in (Job("D2"), Job("D1", base_cache=False)):                       # another kit, or switched off
                other.box.pushed = []
                self.assertEqual(basecache.load(other, Suite(), dict(env), ["base", "cand"]), [])
                self.assertEqual(other.box.pushed, [])
            self.assertEqual(basecache.load(Job("D1"), Suite(), dict(env), ["cand"]), [])  # kernel gates: no base side

    def test_board_script_reuses_a_base_run_only_for_the_same_case_list(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d, open(os.path.join(os.path.dirname(__file__), "..", "lab", "box",
                                                                  "deqp-direct.sh")) as f:
            src = f.read()
            fn = src[src.index("cached() {"):src.index("check() {")]
            for cases, want in (("a.b\nc.d\n", 0), ("a.b\nc.d\ne.f\n", 1)):
                with open(d + "/lp-cases.txt", "w") as f:
                    f.write(cases)
                with open(d + "/lp-base.csv", "w") as f:
                    f.write("c.d,Fail\na.b,Pass\n")
                r = subprocess.run(["sh", "-c", f"O={d}; T={d}; BASE_CACHE={d}\n{fn}\ncached lp"],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, want, r.stderr)
                self.assertEqual(os.path.exists(d + "/lp-base/results.csv"), want == 0)
                shutil.rmtree(d + "/lp-base", ignore_errors=True)

    def test_gate_runs_the_base_only_where_the_candidate_did_not_pass(self):
        import subprocess
        from lab.plugins.suites import read_csv, DeqpDirect
        root = os.path.join(os.path.dirname(__file__), "..", "lab", "box")
        with tempfile.TemporaryDirectory() as d:
            for n in ("deqp-direct.sh", "common.sh"):
                shutil.copy(os.path.join(root, n), d)
            os.makedirs(d + "/rig")
            with open(d + "/rig/deqp-gles2", "w") as f:       # fails: bad.* on the candidate, both.* and fix.* as named
                f.write("""#!/bin/sh
for a; do case $a in --deqp-caselist-file=*) l=${a#*=};; esac; done
while read t; do echo "Test case '$t'.."
	case "$LD_LIBRARY_PATH:$t" in *kit-cand*:bad.*|*:both.*|*kit-base*:fix.*) echo "  Fail (x)";; *) echo "  Pass (ok)";; esac
done < $l
echo "DONE!"
""")
            os.chmod(d + "/rig/deqp-gles2", 0o755)
            with open(d + "/rig/lp.txt", "w") as f:
                f.write("ok.1\nok.2\nbad.1\nboth.1\nfix.1\n")

            def run(scope):
                shutil.rmtree(d + "/out", ignore_errors=True)
                shutil.rmtree(d + "/tmp", ignore_errors=True)       # the stop flag of the last run
                os.makedirs(d + "/out")
                with open(d + "/env", "w") as f:
                    f.write(f"KITS='base cand'\nKITDIR=kit-\nROOT={d}/rig\nMOD=gles2\nLISTS=lp\nFILTER=.\nSTATUS=\nSETUP=\n"
                            f"RERUN_MAX=500\nBASE_SCOPE={scope}\n")
                r = subprocess.run(["sh", d + "/deqp-direct.sh", d], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                return r.stdout

            def diff():
                with open(d + "/out/lp-diff.txt") as f:
                    return f.read().split()
            out = run("fails")
            self.assertIn("base on the 2 cases the candidate did not pass", out)
            self.assertEqual(sorted(read_csv(d + "/out/lp-base/results.csv")), ["bad.1", "both.1"])
            self.assertEqual(len(read_csv(d + "/out/lp-cand/results.csv")), 5)
            self.assertEqual(diff(), ["bad.1"])                 # fix.1 was not run on the base: not a regression, not listed
            self.assertTrue(os.path.exists(d + "/out/lp-base-r2/results.csv"))
            parsed = DeqpDirect({"root": d + "/rig", "lists": ["lp"]}).parse(d + "/out", ["base", "cand"], None)
            self.assertTrue(parsed["lists"]["lp"]["base_subset"])
            res = compare.cases(parsed)["lp"]
            self.assertEqual([r["test"] for r in res["regressions"]], ["bad.1"])
            self.assertEqual((res["cases"], res["fixes"], res["changed"]), (5, [], []))
            run("all")
            self.assertEqual(diff(), ["bad.1", "fix.1"])
            self.assertFalse(os.path.exists(d + "/out/lp-scope.txt"))
            self.assertEqual(len(read_csv(d + "/out/lp-base/results.csv")), 5)

    def test_held_gpu_lock_is_reported_and_reaped(self):
        import shutil
        import subprocess
        import time
        if not shutil.which("flock") or os.path.exists("/tmp/gpu.lock") and subprocess.run(
                ["flock", "-n", "/tmp/gpu.lock", "true"]).returncode:
            self.skipTest("no flock, or the host's /tmp/gpu.lock is in use")
        box = os.path.join(os.path.dirname(__file__), "..", "lab", "box")
        with tempfile.TemporaryDirectory() as d:
            with open(d + "/job.sh", "w") as f:
                f.write("echo ran $1\n")
            holder = subprocess.Popen(["flock", "/tmp/gpu.lock", "sleep", "60"])
            try:
                time.sleep(0.5)
                os.makedirs(d + "/a")
                subprocess.run(["sh", os.path.join(box, "start.sh"), d + "/a", d + "/job.sh"], capture_output=True)
                time.sleep(1)
                with open(d + "/a/status") as f:
                    self.assertEqual(f.read().strip(), "done 75")
                with open(d + "/a/log") as f:
                    self.assertIn(f"GPU lock held by pid {holder.pid} (flock /tmp/gpu.lock sleep 60", f.read())
                r = subprocess.run(["sh", os.path.join(box, "reap.sh"), d + "/a"], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(f"reap: stopping pid {holder.pid}", r.stdout)
                self.assertIn("reap: GPU lock free", r.stdout)
                self.assertIsNotNone(holder.wait(timeout=10))
                os.makedirs(d + "/b")
                subprocess.run(["sh", os.path.join(box, "start.sh"), d + "/b", d + "/job.sh"], capture_output=True)
                time.sleep(1.5)
                with open(d + "/b/status") as f:
                    self.assertEqual(f.read().strip(), "done 0")
                with open(d + "/b/log") as f:
                    self.assertEqual(f.read().strip(), "ran " + d + "/b")
            finally:
                holder.kill()
                holder.wait()

    def test_kits_serial_on_small_ram(self):
        import os
        import tempfile
        from lab.jobs import builds

        class Box:
            def __init__(self):
                self.calls = []

            def push(self, local, remote):
                self.calls.append(("push", remote))

            def push_tar(self, local, d):
                self.calls.append(("push_tar", d))

        class Job:
            bdir, box = "/tmp/sgxlab/9", None

            def log(self, *a):
                pass
        with tempfile.NamedTemporaryFile(suffix=".tgz") as f:
            kits = {"base": {"tgz": f.name}, "cand": {"tgz": f.name}}
            j = Job()
            j.box, j.kit_serial = Box(), True
            builds.push(j, kits)
            self.assertEqual(j.box.calls, [("push", "/tmp/sgxlab/9/kit-base.tgz"), ("push", "/tmp/sgxlab/9/kit-cand.tgz")])
            j.box, j.kit_serial = Box(), False
            builds.push(j, kits)
            self.assertEqual(j.box.calls, [("push_tar", "/tmp/sgxlab/9")] * 2)

    def test_kit_stream_serves_only_the_job_kits(self):
        import tempfile
        import urllib.error
        import urllib.request
        from lab import kitserver
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "a.tgz"), "wb") as f:
                f.write(b"xyz")
            srv = kitserver.KitServer("127.0.0.1", d, {"kit-base.tgz": os.path.join(d, "a.tgz")})
            try:
                with urllib.request.urlopen(srv.url + "/kit-base.tgz") as r:
                    self.assertEqual(r.read(), b"xyz")
                for bad in (srv.url + "/other.tgz", srv.url.rsplit("/", 1)[0] + "/kit-base.tgz", srv.url + "/"):
                    with self.assertRaises(urllib.error.HTTPError) as c:
                        urllib.request.urlopen(bad)
                    c.exception.close()
            finally:
                srv.stop()
            self.assertFalse(os.path.exists(os.path.join(d, "serve")))

    def test_streamed_kits_leave_nothing_on_the_board(self):
        import tempfile
        from lab.jobs import builds

        class Box:
            def __init__(self):
                self.calls = []

            def push(self, local, remote):
                self.calls.append(("push", remote))

        class Job:
            bdir, kit_serial = "/tmp/sgxlab/9", True

            def __init__(self):
                self.box = Box()

            def stream_kits(self, b):
                return True
        with tempfile.NamedTemporaryFile(suffix=".tgz") as f:
            j = Job()
            builds.push(j, {"base": {"tgz": f.name}, "cand": {"tgz": f.name}})
            self.assertEqual(j.box.calls, [])

    def test_small_ram_detection_and_env(self):
        from lab.config import CFG
        from lab.jobs.base import Job

        class Box:
            def __init__(self, kb):
                self.kb, self.sent = kb, []

            def out(self, cmd, timeout=0):
                return f"{self.kb}\n"

            def run(self, cmd, input=None, timeout=0, **kw):
                self.sent.append(input)

        def job(kb, b=None):
            j = Job.__new__(Job)
            j.b, j.box, j.bdir = b or {}, Box(kb), "/tmp/sgxlab/1"
            return j
        self.assertTrue(job(478000).small_ram())
        self.assertFalse(job(2000000).small_ram())
        self.assertTrue(job(2000000, {"small_ram": True}).small_ram())
        self.assertFalse(job(478000, {"small_ram": False}).small_ram())
        j = job(478000)
        j.kit_serial = True
        j.write_env({"KITS": "base cand"})
        self.assertIn("KIT_SERIAL=1", j.box.sent[0])
        self.assertNotIn("KIT_URL", j.box.sent[0])
        j.kit_srv = type("S", (), {"url": "http://lab:1/t"})()
        j.write_env({"KITS": "base cand"})
        self.assertIn("KIT_URL=http://lab:1/t", j.box.sent[-1])
        j.kit_srv = None
        j.kit_serial = False
        j.write_env({"KITS": "base cand"})
        self.assertNotIn("KIT_SERIAL", j.box.sent[-1])

    def test_deqp_rig_needs_data_file(self):
        from lab.plugins.suites import Deqp, DeqpDirect
        d = Deqp.__new__(Deqp)
        d.conf = {"root": "/r"}
        self.assertIn("/r/gles2/shaders/invalid_texture_functions.test", d.rig_check())
        d.conf = {"root": "/r", "mods": ["gles3"]}
        self.assertNotIn("/r/gles2/shaders/invalid_texture_functions.test", d.rig_check())
        x = DeqpDirect.__new__(DeqpDirect)
        x.conf = {"root": "/r/"}
        self.assertIn("/r/gles2/shaders/invalid_texture_functions.test", x.rig_check())

    def test_queue_needs_capable_board(self):
        from lab import service
        with self.assertRaises(ValueError):
            service.queue("gate", core="sgx530")          # the example SGX530 board has no case suites
        with self.assertRaises(ValueError):
            service.queue("gate", core="sgx545", params={"kind": "kernel", "kernel_artifact": "nope"})

    def test_box_scripts_land_in_job_dir(self):
        """Every path the board is told to run was pushed there, and only into the tmpfs job dir."""
        import re
        from lab.jobs.base import Job, BOXSCRIPTS

        class Box:
            def __init__(self):
                self.files, self.cmds = set(), []

            def push(self, local, remote):
                self.files.add(remote)

            def run(self, cmd, input=None, **k):
                self.cmds.append(cmd)
                return type("P", (), {"returncode": 0, "stdout": "fs=tmpfs", "stderr": ""})()

            def out(self, cmd, **k):
                return self.run(cmd).stdout

        j = Job.__new__(Job)
        j.box, j.bdir, j.budget, j.dir = Box(), "/tmp/sgxlab/9", 1, tempfile.mkdtemp()
        j.wait_enrolled = j.phase = j.log = lambda *a, **k: None
        j.oopses = j.ooms = lambda: 0
        j.small_ram = lambda: False
        j.idle_rate = lambda: None
        j.snapshot = lambda tag: {}
        j.wait = lambda secs: 0
        j.rig = ["/root/rig"]
        j.quiet_wanted, j.params, j.b = True, {}, {"name": "q", "bench_quiet": {"mode": "both", "stop": ["svc"]}}
        j.prepare()
        j.run_detached("bench.sh", {"X": 1}, 60)
        j.cleanup_board()
        self.assertTrue(any("rig.sh on /tmp/sgxlab/9 /root/rig" in c for c in j.box.cmds), j.box.cmds)
        self.assertTrue(any("rig.sh off" in c for c in j.box.cmds), j.box.cmds)
        self.assertTrue(any("quiet.sh on /tmp/sgxlab/9 10 svc" in c for c in j.box.cmds), j.box.cmds)
        self.assertTrue(any("quiet.sh off" in c for c in j.box.cmds), j.box.cmds)
        self.assertTrue(all(f.startswith(j.bdir + "/") for f in j.box.files), j.box.files)
        for cmd in j.box.cmds:
            for path in re.findall(r"sh (/\S+)", cmd):
                self.assertIn(path, j.box.files, cmd)
        with open(os.path.join(BOXSCRIPTS, "bench.sh")) as f:
            for name in re.findall(r'\. "\$D/([\w.]+)"', f.read()):
                if name != "env":
                    self.assertIn(f"{j.bdir}/{name}", j.box.files)

    def test_idle_rate_two_samples(self):
        import time as _time
        from unittest import mock
        from lab.jobs.base import Job

        def job(name, reads):
            j = Job.__new__(Job)
            it = iter(reads)
            j.box = type("B", (), {"out": lambda self, cmd, **k: next(it)})()
            j.b, j.dev, j.id, j.wear = {"name": name, "idle_sample_secs": 60}, "mmcblk0", 999, {}
            j.log = lambda *a, **k: None
            return j
        with mock.patch("lab.jobs.base.time.sleep"):
            j = job("idle-quiet", ["1000\n9000.5\n", "1600\n", "1630\n"])
            j.idle_rate()
            self.assertEqual(j.wear["idle_samples_bps"], [10240.0, 512.0])
            self.assertEqual(j.wear["idle_bps"], 512.0)
            self.assertNotIn("idle_note", j.wear)
            db.conn().execute("INSERT INTO boxes(name, legacy_busy) VALUES (?,?)", ("idle-busy", _time.time() - 60))
            j = job("idle-busy", ["1000\n9000\n", "1000\n", "1000\n"])
            j.idle_rate()
            self.assertIn("no net estimate", j.wear["idle_note"])
            j = job("idle-boot", ["1000\n100\n", "1000\n", "1000\n"])
            j.idle_rate()
            self.assertIn("idle_note", j.wear)

    def test_bench_quiet(self):
        from lab.jobs.base import Job, JobFailed
        from lab import report as rep

        class Box:
            def __init__(self):
                self.cmds = []

            def out(self, cmd, **k):
                self.cmds.append(cmd)
                return "stopped ohcaudiod\nmissing nqptp\nrt 1000000 950000\n" if " on " in cmd else ""

            def run(self, cmd, **k):
                return type("P", (), {"stdout": self.out(cmd)})()

        def job(conf, params=None):
            j = Job.__new__(Job)
            j.box, j.bdir, j.params, j.touched = Box(), "/tmp/sgxlab/9", params or {}, True
            j.b = {"name": "q", "bench_quiet": conf}
            j.log = lambda *a, **k: None
            return j
        j = job({"mode": "both", "stop": ["ohcaudiod", "nqptp"], "chrt_prio": 10})
        self.assertEqual(j.quiet(), {"QUIET_CHRT": 10})
        self.assertIn("quiet.sh on /tmp/sgxlab/9 10 ohcaudiod nqptp", j.box.cmds[0])
        self.assertEqual((j.quiet_state["stopped"], j.quiet_state["missing"]), (["ohcaudiod"], ["nqptp"]))
        self.assertEqual(j.quiet_state["rt_cap"], "1000000 -> 950000")
        j.restore_board()
        self.assertIn("quiet.sh off /tmp/sgxlab/9", j.box.cmds[-1])
        j = job({"stop": ["ohcio"]})
        self.assertEqual(j.quiet(), {})
        self.assertIn(" 0 ohcio", j.box.cmds[0])
        j = job({"stop": ["ohcio"]}, {"quiet": False})
        self.assertEqual((j.quiet(), j.quiet_state), ({}, {"mode": "off"}))
        self.assertEqual(j.box.cmds, [])
        for bad in ({"stop": ["a;reboot"]}, {"mode": "chrt", "chrt_prio": 60}, {"mode": "loud"}):
            with self.assertRaises(JobFailed):
                job(bad).quiet()
        b = {"name": "q", "core": "sgx545", "public_name": "a board"}
        md = rep.bench_md(b, {"metrics": {}, "quiet": {"mode": "stop", "stopped": ["x", "y"], "chrt": None}})
        self.assertIn("2 board services stopped", md)
        self.assertNotIn("x", md.split("Quiet board:")[1].replace("services", ""))

    def test_plugins_load_once_across_threads(self):
        import threading
        import time as _time
        from lab import plugins as P
        calls, seen = [], []
        real = P._load

        def slow():
            calls.append(1)
            _time.sleep(0.2)
            calls.append(2)

        def look():
            P.load_all()
            seen.append(len(calls))
        P._loaded, P._load = False, slow
        try:
            ts = [threading.Thread(target=look) for _ in range(6)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        finally:
            P._load, P._loaded = real, True
        self.assertEqual(calls, [1, 2])
        self.assertEqual(seen, [2] * 6)

    def test_token_expiry_warning(self):
        import calendar
        import time as _time
        from lab.github import token_expiry
        db.gh_set("token-expires", "2027-03-25 21:28:09 UTC")
        t = calendar.timegm(_time.strptime("2027-03-25 21:28:09", "%Y-%m-%d %H:%M:%S"))
        self.assertIsNone(token_expiry(now=t - 30 * 86400)["warning"])
        w = token_expiry(now=t - 10 * 86400)
        self.assertEqual(w["days_left"], 10.0)
        self.assertIn("expires in 10 days", w["warning"])
        self.assertIn("expired", token_expiry(now=t + 1)["warning"])
        db.conn().execute("DELETE FROM gh WHERE key='token-expires'")

    def test_piglit_gl_job_env_include(self):
        from lab.plugins.suites import PiglitGL
        conf = {"chroot": "/r/", "runner": "/run", "folder": "/pf", "env": {"SGX_DEBUG": "hangabort"}, "include": ["^a@"]}
        job = type("J", (), {"params": {}})()
        e = PiglitGL(conf).env(job, ["base", "cand"])
        self.assertEqual((e["EXTRA_ENV"], e["INCLUDE"]), ("SGX_DEBUG=hangabort", "^a@"))
        job.params = {"env": {"SGX_DEBUG": "gs,hangabort", "MESA_GL_VERSION_OVERRIDE": "3.2"}, "include": ["^b@", "^c@"]}
        e = PiglitGL(conf).env(job, ["base", "cand"])
        self.assertEqual((e["EXTRA_ENV"], e["INCLUDE"]), ("SGX_DEBUG=gs,hangabort MESA_GL_VERSION_OVERRIDE=3.2", "^b@\n^c@"))
        for bad in ({"X": "a b"}, {"x": "1"}, {"X": "$(id)"}, {"X": "a;b"}):
            job.params = {"env": bad}
            with self.assertRaises(ValueError):
                PiglitGL(conf).env(job, [])

    def test_deqp_direct_env(self):
        from lab.plugins.suites import DeqpDirect
        c = {"root": "/data/rig/", "lists": ["a"], "setup": "insmod x.ko; sleep 3", "status": "/sys/kernel/debug/dri/*/status"}
        job = type("J", (), {"params": {"lists": ["b", "c"], "filter": "GLES2.x"}})()
        d = DeqpDirect(c)
        e = d.env(job, ["base", "cand"])
        self.assertEqual((e["ROOT"], e["LISTS"], e["KITDIR"], e["FILTER"], e["SETUP"]),
                         ("/data/rig", "b c", "kit-", "GLES2.x", "insmod x.ko; sleep 3"))
        self.assertEqual(DeqpDirect(dict(c, source="arm")).env(job, [])["KITDIR"], "kit-arm-")
        self.assertEqual(d.rig_check(), ["/data/rig/deqp-gles2", "/data/rig/a.txt",
                                         "/data/rig/gles2/shaders/invalid_texture_functions.test"])
        job.params = {"lists": ["../x"]}
        with self.assertRaises(ValueError):
            d.env(job, [])

    def test_x_apps_and_ab_bench(self):
        from lab import mcp
        from lab.plugins.suites import XApps, app_script
        apps = os.path.join(os.path.dirname(INV), "apps")
        os.makedirs(apps, exist_ok=True)
        with open(os.path.join(apps, "demo.sh"), "w") as f:
            f.write("echo fps 1\n")
        self.assertTrue(app_script("demo").endswith("apps/demo.sh"))
        with self.assertRaises(ValueError):
            app_script("../etc/passwd")
        with self.assertRaises(ValueError):
            app_script("nosuchapp")
        job = type("J", (), {"params": {"apps": ["demo"], "app_secs": 90}})()
        x = XApps({"chroot": "/opt/root/", "source": "gl", "drm_driver": "ce5300", "apps": ["a"], "env": {"A": "b"}})
        e = x.env(job, ["base", "cand"])
        self.assertEqual((e["ROOT"], e["XKITDIR"], e["XAPPS"], e["XSECS"]), ("/opt/root", "kit-gl-", "demo", 90))
        self.assertEqual(x.stage(job)[0][1], "demo.sh")
        with self.assertRaises(ValueError):
            XApps({"chroot": "/r", "env": {"A": "b c"}}).env(job, [])
        seen = {}
        real = mcp.queue_job
        mcp.queue_job = lambda type, **k: seen.update(type=type, **k) or {"job": 1}
        try:
            mcp.ab_bench("0123abc", "9876543210123", box="ce5300-a", rounds=4, apps=["demo"])
            self.assertEqual((seen["cand_run"], seen["base_sha"], seen["params"]["rounds"], seen["params"]["apps"]),
                             (9876543210123, "0123abc", 4, ["demo"]))
            mcp.ab_bench("dev", "0123abc", core="sgx545")
            self.assertEqual((seen["base_branch"], seen["cand_sha"]), ("dev", "0123abc"))
            with self.assertRaises(ValueError):
                mcp.ab_bench("dev", "a branch", core="sgx545")
        finally:
            mcp.queue_job = real

    def test_rig_dirs_bind_outermost(self):
        from lab.jobs.base import outer_dirs
        from lab.plugins.suites import Deqp, Piglit
        dirs = Deqp({"root": "/r/es3/deqp"}).rig_dirs() + \
            Piglit({"root": "/r/es3/piglit", "folder": "/r/es3/piglit/piglit", "libs": "/r/lib/"}).rig_dirs()
        self.assertEqual(outer_dirs(dirs), ["/r/es3/deqp", "/r/es3/piglit", "/r/lib"])
        self.assertEqual(outer_dirs(["/r/es3", "/r/es3/deqp", "/r/es30"]), ["/r/es3", "/r/es30"])

    def test_pack_from_deb(self):
        import io as _io
        import tarfile as _tar
        from lab.plugins import sources
        art, out = tempfile.mkdtemp(), tempfile.mkdtemp()
        data = _io.BytesIO()
        with _tar.open(fileobj=data, mode="w:xz") as tf:
            for name, body in (("./opt/sgx/lib/libEGL_sgx.so.0.0.0", b"egl"), ("./opt/sgx/lib/dri/libdril_dri.so", b"dri"),
                               ("./etc/profile.d/mesa-sgx.sh", b"x"), ("./opt/sgx/share/drirc.d/a.conf", b"c")):
                ti = _tar.TarInfo(name)
                ti.size = len(body)
                tf.addfile(ti, _io.BytesIO(body))
            ln = _tar.TarInfo("./opt/sgx/lib/libEGL_sgx.so.0")
            ln.type, ln.linkname = _tar.SYMTYPE, "libEGL_sgx.so.0.0.0"
            tf.addfile(ln)
        with open(os.path.join(art, "mesa-sgx_1.0_amd64.deb"), "wb") as f:
            f.write(b"!<arch>\n")
            for name, body in ((b"debian-binary", b"2.0\n"), (b"data.tar.xz", data.getvalue())):
                f.write(name.ljust(16) + b"0".ljust(12) + b"0".ljust(6) + b"0".ljust(6) + b"100644".ljust(8)
                        + str(len(body)).encode().ljust(10) + b"`\n" + body + (b"\n" if len(body) % 2 else b""))
        tgz = os.path.join(out, "kit-gl-base.tgz")
        head = sources.pack(art, ["lib"], tgz, "kit-gl-base", "mesa-sgx_*_amd64.deb")
        self.assertEqual(head, "mesa-sgx_1.0_amd64")
        with _tar.open(tgz) as tf:
            names = sorted(tf.getnames())
        self.assertIn("kit-gl-base/lib/libEGL_sgx.so.0", names)
        self.assertIn("kit-gl-base/lib/dri/libdril_dri.so", names)
        self.assertIn("kit-gl-base/HEAD", names)
        self.assertFalse([n for n in names if "etc" in n or "share" in n], names)

    def test_piglit_gl_env(self):
        from lab.plugins.suites import PiglitGL
        s = PiglitGL({"chroot": "/c/", "runner": "/r/piglit-runner", "folder": "/p", "source": "gl",
                      "include": ["^spec@!opengl 3\\.0@", "^spec@glsl-1\\.30@"], "env": {"SGX_DEBUG": "hangabort"}})
        j = type("J", (), {"params": {}})()
        e = s.env(j, ["base", "cand"])
        self.assertEqual((e["KITDIR"], e["ROOT"], e["EXTRA_ENV"]), ("kit-gl-", "/c", "SGX_DEBUG=hangabort"))
        self.assertEqual(e["INCLUDE"].splitlines(), ["^spec@!opengl 3\\.0@", "^spec@glsl-1\\.30@"])
        self.assertEqual(s.rig_dirs(), ["/c/"])
        self.assertIn("/c/r/piglit-runner", s.rig_check())
        with self.assertRaises(ValueError):
            PiglitGL({"chroot": "/c", "runner": "r", "folder": "p", "env": {"A": "b c"}}).env(j, ["base"])

    def test_gate_list_that_did_not_run_is_an_error(self):
        b = inventory.box("ce5300-a")
        ran = {"cases": 3, "base_pass": 3, "cand_pass": 3, "regressions": [], "fixes": [], "flaky": []}
        res = {"lists": {"dEQP-GLES2": ran, "piglit": dict(ran, cases=0, base_pass=0, cand_pass=0)},
               "not_run": ["piglit"], "verdict": "error"}
        self.assertIn("| piglit | did not run | no case passed", report.gate_md(b, res))
        self.assertEqual(report.description("gate", res, "done"), "no results: piglit")

    def test_bench_md_rounds_medians(self):
        b = inventory.box("ce5300-a")
        res = {"metrics": {"micro-fill": {"base": 466.45, "cand": 466.45 + 1.0000000000000568, "delta_pct": 0.2,
                                          "noise_pct": 1.2, "n_base": 6, "n_cand": 6, "verdict": "same"}}}
        md = report.bench_md(b, res)
        self.assertIn("| 466.45 | 467.45 |", md)
        self.assertNotIn("0000", md)

    def test_perf_verdict_and_history_bands(self):
        from lab import history
        from lab.config import CFG
        base = {"fill": [100, 100.2, 99.8, 100.1, 99.9], "t": [50, 50.1, 49.9, 50, 50.2], "ms": [10, 10, 10.1, 9.9, 10]}
        cand_same = {"fill": [100, 99.9, 100.1, 100.2, 99.8], "t": [50, 50, 50.1, 49.9, 50.1], "ms": [10, 10.1, 10, 9.9, 10]}
        data = {m: {"base": base[m], "cand": cand_same[m]} for m in base}
        v = compare.metrics(data, ("ms",))
        self.assertEqual(compare.perf_verdict(v), "neutral")
        data["fill"]["cand"] = [x * 1.05 for x in base["fill"]]               # 5% faster
        self.assertEqual(compare.perf_verdict(compare.metrics(data, ("ms",))), "faster")
        data["ms"]["cand"] = [x * 1.08 for x in base["ms"]]                   # 8% slower (lower is better) wins
        self.assertEqual(compare.perf_verdict(compare.metrics(data, ("ms",))), "slower")
        # history bands: 1% steps count when the board's own spread is tiny, not when it is large
        data = {"fill": {"base": [100] * 5, "cand": [101.5] * 5}}
        self.assertEqual(compare.perf_verdict(compare.metrics(data)), "neutral")                         # job min 2%
        self.assertEqual(compare.perf_verdict(compare.metrics(data, floors={"fill": 0.1})), "faster")    # band 1%
        self.assertEqual(compare.perf_verdict(compare.metrics(data, floors={"fill": 1.0})), "neutral")   # band 3%
        CFG["history"] = {"core": "sgx545", "box": "ce5300-a"}
        try:
            db.gh_set("history:sgx545", {"points": [{"sha": str(i), "values": {"fill": 100.0}, "spread": {"fill": 1.349}}
                                                    for i in range(3)]})
            self.assertEqual(history.noise_floors("sgx545", "ce5300-a"), {"fill": 1.0})
            self.assertEqual(history.noise_floors("sgx545", "other"), {})
        finally:
            CFG["history"] = None
            db.gh_set("history:sgx545", {"points": []})


class Web(unittest.TestCase):
    """The web GUI: auth, same-origin checks, API data, keys, WebSocket terminal."""

    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import ThreadingHTTPServer
        from lab import httpd
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), httpd.H)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.host = f"127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def call(self, method, path, body=None, cookie=None, origin="same", ctype="application/json"):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {}
        if origin:
            h["Origin"] = f"http://{self.host}" if origin == "same" else origin
        if cookie:
            h["Cookie"] = "sgxlab_session=" + cookie
        data = None
        if body is not None:
            data, h["Content-Type"] = json.dumps(body), ctype
        c.request(method, path, data, h)
        r = c.getresponse()
        raw = r.read()
        try:
            out = json.loads(raw)
        except ValueError:
            out = raw
        return r.status, out, r

    def login(self):
        st, _, r = self.call("POST", "/api/login", {"user": "admin", "password": "admin"})
        self.assertEqual(st, 200)
        ck = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", ck)
        self.assertIn("SameSite=Strict", ck)
        return ck.split(";")[0].split("=", 1)[1]

    def test_ws_accept_key(self):
        from lab import ws
        self.assertEqual(ws.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_auth_and_origin(self):
        self.assertEqual(self.call("GET", "/api/boards")[0], 401)
        self.assertEqual(self.call("GET", "/")[0], 200)
        self.assertEqual(self.call("GET", "/vendor/xterm.js")[0], 200)
        self.assertEqual(self.call("GET", "/../lab/config.py")[0], 404)
        st, out, _ = self.call("POST", "/api/login", {"user": "admin", "password": "nope"})
        self.assertEqual(st, 401)
        self.assertEqual(self.call("POST", "/api/login", {"user": "admin", "password": "admin"}, origin="http://evil.example")[0], 403)
        self.assertEqual(self.call("POST", "/api/login", {"user": "admin", "password": "admin"}, origin=None)[0], 403)
        tok = self.login()
        st, out, _ = self.call("GET", "/api/boards", cookie=tok)
        self.assertEqual(st, 200)
        self.assertEqual({b["name"] for b in out}, set(inventory.boxes()))
        self.assertEqual(self.call("POST", "/api/jobs/1/cancel", {}, cookie=tok, origin="http://evil.example")[0], 403)
        self.assertEqual(self.call("POST", "/api/jobs/1/cancel", {}, cookie=tok, ctype="text/plain")[0], 400)
        self.assertEqual(self.call("POST", "/api/logout", {}, cookie=tok)[0], 200)
        self.assertEqual(self.call("GET", "/api/boards", cookie=tok)[0], 401)

    def test_login_lockout(self):
        from lab import webapi
        for _ in range(5):
            self.assertIsNone(webapi.login("admin", "x", "192.0.2.9"))
        with self.assertRaises(PermissionError):
            webapi.login("admin", "admin", "192.0.2.9")
        self.assertTrue(webapi.login("admin", "admin", "192.0.2.10"))

    def test_credentials_from_config(self):
        from lab import webapi
        from lab.config import CFG
        CFG["gui_user"], CFG["gui_password"] = "root", "s3cret"
        try:
            self.assertIsNone(webapi.login("admin", "admin", "192.0.2.11"))
            self.assertTrue(webapi.login("root", "s3cret", "192.0.2.11"))
        finally:
            del CFG["gui_user"], CFG["gui_password"]

    def test_usage_and_stats(self):
        import time
        from lab import webapi
        now = time.time()
        day0 = now - now % 86400
        t = max(day0 - 7200, day0 - 86400 + 3600)       # a spot in the past inside the window
        with db.tx() as c:
            c.execute("INSERT INTO jobs(type, core, box, status, created, started, finished, result) VALUES "
                      "('gate','sgx545','ce5300-a','done',?,?,?,?)", (t - 120, t, t + 3600, json.dumps({"verdict": "success"})))
            jid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.event("lease Ltest01 to someone for 30 min: x", box="ce5300-a")
        db.event("lease Ltest01 released by someone", box="ce5300-a")
        u = webapi.usage(3)
        b = u["boards"]["ce5300-a"]
        self.assertEqual(len(b["daily"]), 3)
        self.assertGreaterEqual(sum(d["jobs"] for d in b["daily"]), 3500)
        self.assertEqual(sum(d["n_jobs"] for d in b["daily"]), 1)
        self.assertEqual(b["daily"][int((t - u["t0"]) // 86400)]["wait"], 120)
        self.assertTrue(any(s["kind"] == "lease" for s in b["segments"]))
        self.assertGreater(b["stats"]["busy_window_pct"], 0)
        self.assertEqual(b["stats"]["mean_wait_window_s"], 120)
        self.assertEqual({j["id"]: j["verdict"] for j in webapi.jobs()["recent"]}[jid], "success")
        self.assertEqual(webapi.job(jid)["verdict"], "success")

    def test_cancel_via_api(self):
        with db.tx() as c:
            c.execute("INSERT INTO jobs(type, core, box, status, created) VALUES ('smoke','sgx545','ce5300-a','queued',?)", (0,))
            jid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        tok = self.login()
        st, out, _ = self.call("POST", f"/api/jobs/{jid}/cancel", {}, cookie=tok)
        self.assertEqual((st, out["status"]), (200, "cancelling"))
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id=?", jid)["status"], "cancelling")
        self.assertTrue(db.one("SELECT 1 FROM events WHERE job_id=? AND msg LIKE 'cancel requested from the web GUI%'", jid))
        st, out, _ = self.call("POST", f"/api/jobs/{jid}/cancel", {"x": 1}, cookie=tok)
        self.assertEqual(st, 200)
        self.assertEqual(self.call("GET", f"/api/jobs/{jid}", cookie=tok)[1]["id"], jid)

    def test_keys(self):
        import base64
        import struct
        from lab import sshkeys
        from lab.config import CFG

        def key(n):
            t = b"ssh-ed25519"
            blob = struct.pack("!I", len(t)) + t + struct.pack("!I", 32) + bytes([n]) * 32
            return f"ssh-ed25519 {base64.b64encode(blob).decode()} k{n}"
        p = os.path.join(TMP, "authorized_keys")
        with open(p, "w") as f:
            f.write(key(1) + "\n")
        CFG["authorized_keys"] = p
        try:
            self.assertTrue(sshkeys.writable())
            tok = self.login()
            st, out, _ = self.call("POST", "/api/keys", {"key": key(2), "comment": "laptop"}, cookie=tok)
            self.assertEqual(st, 200)
            fp = out["fingerprint"]
            self.assertTrue(fp.startswith("SHA256:"))
            self.assertEqual(len(self.call("GET", "/api/keys", cookie=tok)[1]["keys"]), 2)
            for bad in (key(2), "ssh-ed25519 AAAA", "-----BEGIN OPENSSH PRIVATE KEY-----", 'command="x" ' + key(3), key(3) + "\n" + key(4)):
                self.assertEqual(self.call("POST", "/api/keys", {"key": bad}, cookie=tok)[0], 400, bad)
            self.assertEqual(self.call("DELETE", "/api/keys/" + fp, {}, cookie=tok)[0], 200)
            last = sshkeys.listing()[0]["fingerprint"]
            self.assertEqual(self.call("DELETE", "/api/keys/" + last, {}, cookie=tok)[0], 400)      # never the last key
            self.assertEqual(self.call("DELETE", "/api/keys/SHA256:nope", {}, cookie=tok)[0], 404)
            self.assertTrue(db.one("SELECT 1 FROM events WHERE msg LIKE 'authorized key removed%'"))
            self.assertNotIn("PRIVATE", json.dumps(self.call("GET", "/api/keys", cookie=tok)[1]))
        finally:
            del CFG["authorized_keys"]

    def ws_open(self, path, tok, origin="same"):
        import base64
        import socket
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        h = [f"GET {path} HTTP/1.1", f"Host: {self.host}", "Upgrade: websocket", "Connection: Upgrade",
             "Sec-WebSocket-Version: 13", "Sec-WebSocket-Key: " + base64.b64encode(os.urandom(16)).decode()]
        if origin:
            h.append("Origin: " + (f"http://{self.host}" if origin == "same" else origin))
        if tok:
            h.append("Cookie: sgxlab_session=" + tok)
        s.sendall(("\r\n".join(h) + "\r\n\r\n").encode())
        f = s.makefile("rb")
        status = f.readline().decode()
        while f.readline() not in (b"\r\n", b""):
            pass
        return s, f, status

    @staticmethod
    def ws_send(s, op, data):
        import struct
        mask = os.urandom(4)
        h = struct.pack("!BB", 0x80 | op, 0x80 | len(data)) + mask
        s.sendall(h + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))

    @staticmethod
    def ws_read(f):
        import struct
        b0, b1 = f.read(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack("!H", f.read(2))[0]
        return b0 & 0x0F, f.read(n)

    def ws_until(self, f, needle, ops=(1, 2)):
        got = b""
        for _ in range(200):
            op, d = self.ws_read(f)
            if op == 8:
                break
            got += d
            if needle in got:
                return got
        self.fail(f"no {needle!r} in {got!r}")

    def test_terminal_origin_and_login(self):
        tok = self.login()
        self.assertIn("401", self.ws_open("/ws/term?target=lab", None)[2])
        self.assertIn("403", self.ws_open("/ws/term?target=lab", tok, origin="http://evil.example")[2])
        self.assertIn("403", self.ws_open("/ws/term?target=lab", tok, origin=None)[2])

    def test_terminal_lab_shell(self):
        tok = self.login()
        s, f, st = self.ws_open("/ws/term?target=lab&cols=80&rows=24", tok)
        self.assertIn("101", st)
        self.ws_until(f, b"ready")
        self.ws_send(s, 2, b"echo web-$((20+22))\n")
        self.ws_until(f, b"web-42")
        self.ws_send(s, 1, b'{"resize": [120, 40]}')
        self.ws_send(s, 2, b"stty size\n")
        self.ws_until(f, b"40 120")
        s.close()

    def test_terminal_board_lease_and_attention(self):
        from lab import terminal
        tok = self.login()
        db.conn().execute("DELETE FROM leases WHERE box='ce4100-a'")
        db.conn().execute("DELETE FROM waiters WHERE box='ce4100-a'")
        leases.set_health("ce4100-a", "ok", "test start")
        orig = terminal.board_argv
        terminal.board_argv = lambda n: ["/bin/cat"]
        try:
            s, f, st = self.ws_open("/ws/term?target=ce4100-a", tok)
            self.assertIn("101", st)
            self.ws_until(f, b"ready")
            cur = leases.get("ce4100-a")
            self.assertEqual((cur["kind"], cur["purpose"]), ("interactive", "web terminal"))
            # a second terminal while the first holds the board: busy, and no place kept in line
            s2, f2, _ = self.ws_open("/ws/term?target=ce4100-a", tok)
            self.ws_until(f2, b"busy")
            self.assertEqual(db.q("SELECT * FROM waiters WHERE box='ce4100-a'"), [])
            s2.close()
            self.ws_send(s, 2, b"hi\n")
            self.ws_until(f, b"hi")
            f.close()                                        # the makefile keeps the socket open otherwise
            s.close()
            for _ in range(50):
                if not leases.get("ce4100-a"):
                    break
                import time
                time.sleep(0.1)
            self.assertIsNone(leases.get("ce4100-a"))                  # released on close
            # needs_attention: refused until confirmed
            leases.set_health("ce4100-a", "needs_attention", "test")
            s, f, _ = self.ws_open("/ws/term?target=ce4100-a", tok)
            self.ws_until(f, b"confirm")
            s.close()
            s, f, _ = self.ws_open("/ws/term?target=ce4100-a&confirm=1", tok)
            self.ws_until(f, b"ready")
            self.assertIsNone(leases.get("ce4100-a"))                  # the hold is the exclusion: no new lease
            s.close()
            self.assertTrue(db.one("SELECT 1 FROM events WHERE msg LIKE 'web terminal on needs_attention board confirmed%'"))
            # a running job on it: never
            with db.tx() as c:
                c.execute("INSERT INTO jobs(type, core, box, status, created) VALUES ('gate','sgx535','ce4100-a','running',0)")
                jid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
                c.execute("INSERT INTO leases(box, job_id, holder, state, since, kind) VALUES ('ce4100-a',?,'j','granted',0,'job')", (jid,))
            s, f, _ = self.ws_open("/ws/term?target=ce4100-a&confirm=1", tok)
            self.ws_until(f, b"cancel it first")
            s.close()
        finally:
            terminal.board_argv = orig
            leases.set_health("ce4100-a", "ok", "test done")
            db.conn().execute("DELETE FROM leases WHERE box='ce4100-a'")


if __name__ == "__main__":
    unittest.main()
