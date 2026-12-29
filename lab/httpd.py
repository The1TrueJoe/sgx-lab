"""HTTP server, LAN only (http_allow subnets):
- GET /boot/<job>/<token>/<file>: RAM-boot payloads for a running job; the token is random per boot.
- The web GUI (docs/gui.md): a login page, static files, a JSON API and the terminal WebSocket. Everything
  but the login page and its static files needs a session cookie (or the http-token secret as a Bearer token);
  POSTs and WebSockets must carry an Origin that matches the Host."""
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit
from . import db, webapi
from .config import CFG

PATH = re.compile(r"^/boot/(\d+)/([0-9a-f]{24})/(kernel|initrd|fetched)$")
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
COOKIE = "sgxlab_session"
STATIC = re.compile(r"^/(?:static/)?((?:vendor/)?[\w.-]+\.(?:html|js|css|svg|ico))$")
PHOTO = re.compile(r"^/photos/([\w.-]+\.(?:jpe?g|png|webp))$")


def allowed(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in ipaddress.ip_network(n) for n in CFG.get("http_allow") or [])


def token_ok(handler):
    from . import secrets
    auth = handler.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return False
    try:
        want = secrets.get("http-token")
    except Exception:
        return False
    return bool(want) and hmac.compare_digest(auth[7:].encode(), want.encode())


def same_origin(handler):
    o = handler.headers.get("Origin")
    h = handler.headers.get("Host")
    return bool(o and h and urlsplit(o).netloc.lower() == h.lower())


class H(BaseHTTPRequestHandler):
    server_version = "sgx-lab"

    # plumbing
    def cookie(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return None

    def who(self):
        s = webapi.session(self.cookie())
        return s["user"] if s else ("token" if token_ok(self) else None)

    def reply(self, code, body=b"", ctype="application/json", extra=()):
        if not isinstance(body, bytes):
            body = json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; connect-src 'self' ws://%s" % (self.headers.get("Host") or ""))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def err(self, code, msg):
        self.reply(code, {"error": msg})

    def json_body(self):
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise ValueError("send application/json")
        n = int(self.headers.get("Content-Length") or 0)
        if n > 65536:
            raise ValueError("body too large")
        return json.loads(self.rfile.read(n) or b"{}")

    def static(self, name, cache=300):
        p = os.path.realpath(os.path.join(WEB, name))
        if not p.startswith(WEB + os.sep) or not os.path.isfile(p):
            self.send_error(404)
            return
        with open(p, "rb") as f:
            self.reply(200, f.read(), (mimetypes.guess_type(p)[0] or "application/octet-stream") + (
                "; charset=utf-8" if p.endswith((".html", ".js", ".css")) else ""),
                [("Cache-Control", f"max-age={cache}" if "vendor/" in name else "no-cache")])

    # GET
    def do_GET(self):
        if not allowed(self.client_address[0]):
            self.send_error(403)
            return
        u = urlsplit(self.path)
        path = u.path
        if path in ("/", "/index.html"):
            return self.static("index.html")
        m = STATIC.match(path)
        if m:
            return self.static(m.group(1))
        if path.startswith("/api/") or path.startswith("/photos/") or path == "/ws/term":
            return self.gui_get(path, parse_qs(u.query))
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


    def gui_get(self, path, q):
        who = self.who()
        if path == "/api/session":
            if not who:
                return self.err(401, "login needed")
            from .github import token_expiry
            return self.reply(200, {"user": who, "authenticated": True, "warning": token_expiry()["warning"]})
        if not who:
            return self.err(401, "login needed")
        m = PHOTO.match(path)
        if m:
            d = CFG.get("photos_dir") or "/etc/sgx-lab/photos"
            p = os.path.join(d, m.group(1))
            if not os.path.isfile(p):
                return self.send_error(404)
            with open(p, "rb") as f:
                return self.reply(200, f.read(), mimetypes.guess_type(p)[0] or "image/jpeg",
                                  [("Cache-Control", "max-age=3600")])
        try:
            if path == "/ws/term":
                return self.terminal(q, who)
            if path == "/api/boards":
                return self.reply(200, webapi.boards())
            if path == "/api/usage":
                return self.reply(200, webapi.usage(int((q.get("days") or ["14"])[0])))
            if path == "/api/jobs":
                return self.reply(200, webapi.jobs())
            m = re.match(r"^/api/jobs/(\d+)$", path)
            if m:
                return self.reply(200, webapi.job(m.group(1)))
            if path == "/api/keys":
                from . import sshkeys
                return self.reply(200, {"keys": sshkeys.listing(), "writable": sshkeys.writable(),
                                        "lab_key": sshkeys.lab_key()})
        except KeyError as e:
            return self.err(404, str(e.args[0]))
        self.err(404, "no such endpoint")

    def terminal(self, q, who):
        from . import terminal, ws as wsmod
        key = self.headers.get("Sec-WebSocket-Key")
        if "websocket" not in (self.headers.get("Upgrade") or "").lower() or not key:
            return self.err(400, "WebSocket only")
        if not same_origin(self):
            return self.err(403, "bad Origin")
        target = (q.get("target") or [""])[0]
        if not re.match(r"^[\w.-]{1,40}$", target):
            return self.err(400, "bad target")
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", wsmod.accept_key(key))
        self.end_headers()
        self.close_connection = True
        import socket
        sock = self.connection
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for opt, v in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
            if hasattr(socket, opt):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), v)
        dim = lambda k, d: max(1, min(int((q.get(k) or [d])[0]), 500))   # noqa: E731
        terminal.run(wsmod.WS(self.rfile, sock), target, f"{who}@{self.client_address[0]}",
                     confirm=(q.get("confirm") or [""])[0] == "1", cols=dim("cols", 100), rows=dim("rows", 30))

    # POST, DELETE
    def gui_write(self, method):
        if not allowed(self.client_address[0]):
            return self.send_error(403)
        path = urlsplit(self.path).path
        if not same_origin(self):
            return self.err(403, "bad Origin")
        try:
            body = self.json_body()
            ip = self.client_address[0]
            if path == "/api/login" and method == "POST":
                try:
                    tok = webapi.login(body.get("user", ""), body.get("password", ""), ip)
                except PermissionError as e:
                    return self.err(429, str(e))
                if not tok:
                    db.event(f"web GUI login failed from {ip}", level="warn")
                    return self.err(401, "wrong user or password")
                db.event(f"web GUI login from {ip}")
                return self.reply(200, {"user": webapi.session(tok)["user"]}, extra=[(
                    "Set-Cookie", f"{COOKIE}={tok}; HttpOnly; SameSite=Strict; Path=/; Max-Age={webapi.SESSION_S}")])
            who = self.who()
            if not who:
                return self.err(401, "login needed")
            who = f"{who}@{ip}"
            if path == "/api/logout" and method == "POST":
                webapi.logout(self.cookie())
                return self.reply(200, {}, extra=[("Set-Cookie", f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")])
            m = re.match(r"^/api/jobs/(\d+)/cancel$", path)
            if m and method == "POST":
                return self.reply(200, webapi.cancel(m.group(1), who))
            from . import sshkeys
            if path == "/api/keys" and method == "POST":
                r = sshkeys.add(body.get("key", ""), body.get("comment", ""))
                db.event(f"authorized key added from the web GUI by {who}: {r['fingerprint']} {r['comment']}", level="warn")
                return self.reply(200, r)
            m = re.match(r"^/api/keys/(SHA256:[\w+/]+)$", unquote(path))
            if m and method == "DELETE":
                r = sshkeys.remove(m.group(1))
                db.event(f"authorized key removed from the web GUI by {who}: {r['fingerprint']} {r['comment']}", level="warn")
                return self.reply(200, r)
            self.err(404, "no such endpoint")
        except KeyError as e:
            self.err(404, str(e.args[0]))
        except ValueError as e:
            self.err(400, str(e.args[0]) if e.args else "bad request")
        except PermissionError as e:
            self.err(409, str(e))

    def do_POST(self):
        self.gui_write("POST")

    def do_DELETE(self):
        self.gui_write("DELETE")

    def log_message(self, fmt, *a):
        pass


def start():
    srv = ThreadingHTTPServer((CFG["http_bind"], CFG["http_port"]), H)
    t = threading.Thread(target=srv.serve_forever, name="httpd", daemon=True)
    t.start()
    return srv
