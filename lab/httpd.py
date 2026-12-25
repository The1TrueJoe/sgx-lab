"""Small read-only HTTP server, LAN only (http_allow subnets):
- GET /boot/<job>/<token>/<file>: RAM-boot payloads for a running job; the token is random per boot.
- GET /?t=<token>: the dashboard, behind the http-token secret (disabled until one is stored)."""
import hmac
import ipaddress
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from . import db
from .config import CFG

PATH = re.compile(r"^/boot/(\d+)/([0-9a-f]{24})/(kernel|initrd|fetched)$")


def allowed(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in ipaddress.ip_network(n) for n in CFG.get("http_allow") or [])


def dash_ok(handler, query):
    from . import secrets
    want = secrets.get("http-token")
    if not want:
        return False
    got = (query.get("t") or [""])[0]
    auth = handler.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        got = auth[7:]
    return bool(got) and hmac.compare_digest(got.encode(), want.encode())


class H(BaseHTTPRequestHandler):
    server_version = "sgx-lab"

    def do_GET(self):
        if not allowed(self.client_address[0]):
            self.send_error(403)
            return
        u = urlsplit(self.path)
        if u.path in ("/", "/index.html"):
            if not dash_ok(self, parse_qs(u.query)):
                self.send_error(403, "dashboard needs ?t=<http-token> (sgx-lab secret set http-token)")
                return
            b = dashboard_html().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        m = PATH.match(self.path)
        if not m:
            self.send_error(404)
            return
        job, token, f = m.groups()
        d = os.path.join(CFG["jobs_dir"], job, "boot", token)
        j = db.one("SELECT status FROM jobs WHERE id=?", int(job))
        if not os.path.isdir(d) or not j or j["status"] not in ("running", "cancelling"):
            self.send_error(404)
            return
        if f == "fetched":
            open(os.path.join(d, ".fetched"), "w").close()
            db.event(f"RAM-boot kernel fetched by {self.client_address[0]}", job_id=int(job))
            self.send_response(204)
            self.end_headers()
            return
        p = os.path.join(d, f)
        if not os.path.isfile(p):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(os.path.getsize(p)))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        with open(p, "rb") as fh:
            while True:
                c = fh.read(1 << 16)
                if not c:
                    break
                self.wfile.write(c)

    def log_message(self, fmt, *a):
        pass


def start():
    srv = ThreadingHTTPServer((CFG["http_bind"], CFG["http_port"]), H)
    t = threading.Thread(target=srv.serve_forever, name="httpd", daemon=True)
    t.start()
    return srv


def _wear_cell(x):
    import json
    return f"job {x['job_id']}: {int(json.loads(x['value'])):,} B ({x['metric'].split(':')[1]})"


def dashboard_html():
    import html
    import json
    import time
    from . import inventory, leases
    rows = []
    for n, b in inventory.boxes().items():
        r = db.one("SELECT * FROM boxes WHERE name=?", n) or {}
        l = leases.get(n)
        w = db.q("SELECT job_id, metric, value FROM wear WHERE box=? AND metric LIKE 'bytes_written:%' "
                 "ORDER BY id DESC LIMIT 5", n)
        life = db.one("SELECT value FROM wear WHERE box=? AND metric='emmc_life' ORDER BY id DESC LIMIT 1", n)
        rows.append(f"<tr><td>{n}</td><td>{b['core']}</td><td>{r.get('ip') or ''}</td><td>{r.get('health', 'ok')}</td>"
                    f"<td>{html.escape(l['holder'][:70]) if l else ''}</td>"
                    f"<td>{html.escape(json.loads(life['value'])) if life else ''}</td>"
                    f"<td>{'<br>'.join(_wear_cell(x) for x in w)}</td></tr>")
    jobs = db.q("SELECT id, type, core, box, status, phase, pr, created FROM jobs ORDER BY id DESC LIMIT 25")
    jr = "".join(f"<tr><td>{j['id']}</td><td>{j['type']}</td><td>{j['core']}</td><td>{j['box'] or ''}</td>"
                 f"<td>{j['status']}</td><td>{html.escape(j['phase'] or '')}</td><td>{j['pr'] or ''}</td>"
                 f"<td>{time.strftime('%m-%d %H:%M', time.gmtime(j['created']))}</td></tr>" for j in jobs)
    from .github import token_expiry
    w = token_expiry()["warning"]
    banner = f"<p style='background:#fde68a;padding:8px'>{html.escape(w)}</p>" if w else ""
    return ("<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=60><title>sgx-lab</title>"
            "<style>body{font:14px system-ui;margin:2em}td,th{padding:4px 10px;border-bottom:1px solid #ddd;text-align:left}</style>"
            "<h1>sgx-lab</h1>" + banner + "<h2>Boards</h2><table><tr><th>Board</th><th>Core</th><th>IP</th><th>Health</th><th>Lease</th>"
            "<th>eMMC life fields</th><th>Bytes written (last jobs)</th></tr>" + "".join(rows) + "</table>"
            "<h2>Jobs</h2><table><tr><th>#</th><th>Type</th><th>Core</th><th>Box</th><th>Status</th><th>Phase</th>"
            "<th>PR</th><th>Queued (UTC)</th></tr>" + jr + "</table>")
