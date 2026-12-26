"""sgx-lab command line."""
import argparse
import json
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sgx-lab")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("serve", help="run the service (scheduler, poller, boot HTTP)")
    sp.add_parser("mcp", help="MCP server on stdio")
    s = sp.add_parser("secret", help="encrypted store")
    s.add_argument("op", choices=["init", "set", "list", "rm", "check"])
    s.add_argument("name", nargs="?")
    sp.add_parser("boxes")
    st = sp.add_parser("stage", help="store a CI artifact zip read from stdin in the artifact cache")
    st.add_argument("repo")
    st.add_argument("run", type=int)
    st.add_argument("artifact")
    st.add_argument("--sha", required=True)
    st.add_argument("--workflow", required=True)
    st.add_argument("--branch")
    st.add_argument("--event")
    sp.add_parser("plugins", help="list the plugins this lab has")
    sp.add_parser("check-inventory", help="load every board and instantiate its plugins")
    f = sp.add_parser("find", help="locate a board (its discovery plugin)")
    f.add_argument("box")
    q = sp.add_parser("queue")
    q.add_argument("type")
    q.add_argument("--core")
    q.add_argument("--box")
    q.add_argument("--pr", type=int)
    q.add_argument("--cand-sha")
    q.add_argument("--cand-run", type=int)
    q.add_argument("--base-run", type=int)
    q.add_argument("--params", default="{}")
    dr = sp.add_parser("drain", help="on|off|status: start no new job (running ones finish), for a clean restart")
    dr.add_argument("state", choices=["on", "off", "status"])
    ab = sp.add_parser("ab", help="A/B bench of two CI builds (SHA, run id, or base branch) in one boot")
    ab.add_argument("base")
    ab.add_argument("cand")
    ab.add_argument("--box")
    ab.add_argument("--core")
    ab.add_argument("--rounds", type=int, default=6)
    ab.add_argument("--secs", type=int, default=5)
    ab.add_argument("--suites", help="comma list: sgx-bench,glmark2,x-apps,...")
    ab.add_argument("--apps", help="comma list of app names for x-apps")
    rp = sp.add_parser("report", help="a finished bench job as a table")
    rp.add_argument("id", type=int)
    j = sp.add_parser("jobs")
    j.add_argument("-n", type=int, default=20)
    js = sp.add_parser("job")
    js.add_argument("id", type=int)
    c = sp.add_parser("cancel")
    c.add_argument("id", type=int)
    p = sp.add_parser("power")
    p.add_argument("box")
    p.add_argument("op", choices=["state", "cycle"])
    p.add_argument("--reason", default="cli")
    pl = sp.add_parser("plugs", help="discover Kasa plugs on a subnet")
    pl.add_argument("subnet")
    w = sp.add_parser("wear")
    w.add_argument("box", nargs="?")
    cl = sp.add_parser("clear")
    cl.add_argument("box")
    cl.add_argument("note")
    ls = sp.add_parser("lease", help="take, renew, release or list a board lease (the MCP's acquire_board ...)")
    ls.add_argument("op", choices=["acquire", "renew", "release", "list", "show"])
    ls.add_argument("target", nargs="?", help="acquire: the box; renew/release/show: the lease id")
    ls.add_argument("--box-only", action="store_true", help="show: print only the lease's board")
    ls.add_argument("--holder", help="this session's name")
    ls.add_argument("--purpose", default="")
    ls.add_argument("--ttl", type=int, help="minutes (default 60)")
    ls.add_argument("--wait", type=int, default=0, help="seconds to wait in line (max 600)")
    ls.add_argument("--attention", help="release: mark the board needs_attention (oops, wedge) instead")
    sp.add_parser("health")
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        from . import service
        service.serve()
    elif a.cmd == "mcp":
        from . import mcp
        mcp.main()
    elif a.cmd == "secret":
        from . import secrets
        if a.op == "init":
            print("age recipient:", secrets.init())
        elif a.op == "set":
            secrets.set_interactive(a.name)
            print(f"stored {a.name}")
        elif a.op == "list":
            print("\n".join(secrets.names()))
        elif a.op == "rm":
            secrets.delete(a.name)
        elif a.op == "check":
            v = secrets.get(a.name)
            print(f"{a.name}: {'present, ' + str(len(v)) + ' chars' if v else 'missing'}")
    elif a.cmd == "boxes":
        from . import mcp
        print(json.dumps(mcp.list_boxes(), indent=1))
    elif a.cmd == "find":
        from . import inventory
        b = inventory.box(a.box)
        print(inventory.plugin(b, "discovery").locate() or "not found")
    elif a.cmd == "stage":
        import os
        import re
        import shutil
        from .plugins import sources
        if not re.match(r"^[\w.-]+/[\w.-]+$", a.repo) or not re.match(r"^[\w.-]+$", a.artifact):
            sys.exit("bad repo or artifact name")
        os.makedirs(sources.cache_root(), exist_ok=True)
        z = os.path.join(sources.cache_root(), f".stage-{a.run}-{os.getpid()}.zip")
        try:
            with open(z, "wb") as f:
                shutil.copyfileobj(sys.stdin.buffer, f, 1 << 20)
            run = {"id": a.run, "head_sha": a.sha, "head_branch": a.branch, "event": a.event}
            print(sources.cache_store(a.repo, run, a.artifact, z, a.workflow))
        finally:
            if os.path.exists(z):
                os.unlink(z)
    elif a.cmd == "plugins":
        from . import plugins
        print(json.dumps(plugins.available(), indent=1))
    elif a.cmd == "check-inventory":
        from . import inventory
        for n, b in inventory.boxes().items():
            got = {k: type(inventory.plugin(b, k)).__name__ for k in ("discovery", "transport", "power", "board")}
            got["suites"] = [type(inventory.suite(b, s)).__name__ for s in b["suites"]]
            got["sources"] = [type(inventory.source(b, r)).__name__ for r in b["sources"]]
            print(n, json.dumps(got))
    elif a.cmd == "queue":
        from . import mcp
        print(mcp.queue_job(a.type, core=a.core, box=a.box, pr=a.pr, cand_sha=a.cand_sha, cand_run=a.cand_run,
                            base_run=a.base_run, params=json.loads(a.params), requester="cli"))
    elif a.cmd == "jobs":
        from . import mcp
        for r in mcp.list_jobs(a.n):
            print(r)
    elif a.cmd == "job":
        from . import mcp
        print(json.dumps(mcp.job_status(a.id), indent=1, default=str))
    elif a.cmd == "cancel":
        from . import mcp
        print(mcp.cancel_job(a.id))
    elif a.cmd == "power":
        from . import inventory, mcp
        if a.op == "state":
            print(inventory.plugin(inventory.box(a.box), "power").state())
        else:
            print(mcp.power_cycle(a.box, a.reason))
    elif a.cmd == "plugs":
        from .plugins import kasa_proto as kasa
        for ip, alias, si in kasa.discover(a.subnet):
            print(ip, alias, si.get("model"), "on" if si.get("relay_state") else "off")
    elif a.cmd == "wear":
        from . import mcp
        print(json.dumps(mcp.wear_report(a.box), indent=1, default=str))
    elif a.cmd == "clear":
        from . import mcp
        print(json.dumps(mcp.clear_attention(a.box, a.note), indent=1, default=str))
    elif a.cmd == "drain":
        from . import db
        if a.state != "status":
            db.gh_set("drain", a.state == "on")
        n = db.one("SELECT COUNT(*) AS n FROM jobs WHERE status IN ('running','cancelling')")["n"]
        print(f"drain {'on' if db.gh_get('drain') else 'off'}; {n} job(s) running")
    elif a.cmd == "ab":
        from . import mcp
        r = mcp.ab_bench(a.base, a.cand, box=a.box, core=a.core, rounds=a.rounds, secs=a.secs,
                         suites=a.suites.split(",") if a.suites else None, apps=a.apps.split(",") if a.apps else None,
                         requester="cli")
        print(r)
    elif a.cmd == "report":
        from . import mcp
        print(json.dumps(mcp.bench_report(a.id), indent=1, default=str))
    elif a.cmd == "lease":
        from . import leases
        if a.op in ("acquire", "renew", "release", "show") and not a.target:
            ap.error(f"lease {a.op} needs {'a box' if a.op == 'acquire' else 'a lease id'}")
        try:
            if a.op == "acquire":
                r = leases.acquire(a.target, a.holder, a.purpose, a.ttl or 60, a.wait)
            elif a.op == "renew":
                r = leases.renew(a.target, a.ttl)
            elif a.op == "release":
                r = leases.release_lease(a.target, a.attention)
            elif a.op == "show":
                r = leases.show(a.target)
                if a.box_only:
                    print(r["box"])
                    return
            else:
                r = leases.mine(a.holder)
        except (ValueError, KeyError) as e:
            print(f"error: {e}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(r, indent=1, default=str))
        if a.op == "acquire" and not r.get("granted"):
            sys.exit(3)
    elif a.cmd == "health":
        from . import mcp
        print(json.dumps(mcp.lab_health(), indent=1, default=str))


if __name__ == "__main__":
    main()
