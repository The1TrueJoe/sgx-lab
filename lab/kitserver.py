"""Serves a job's kit tarballs to its board over the LAN, for the job's length. A small-RAM board streams a kit
out of this into tar when it needs it, so no tarball sits in its tmpfs next to the extracted kit."""
import os
import secrets
import shutil
import socket
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def list_directory(self, path):
        self.send_error(404)


def own_address(peer):
    """The lab's address on the route to the board."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer, 9))
        return s.getsockname()[0]
    finally:
        s.close()


class KitServer:
    """files: {name: path}. Only those are served, under an unguessable prefix, on the interface facing peer."""

    def __init__(self, peer, workdir, files):
        self.token = secrets.token_urlsafe(12)
        self.root = os.path.join(workdir, "serve")
        d = os.path.join(self.root, self.token)
        os.makedirs(d)
        for name, path in files.items():
            os.symlink(os.path.abspath(path), os.path.join(d, name))
        ip = own_address(peer)
        self.httpd = ThreadingHTTPServer((ip, 0), partial(_Handler, directory=self.root))
        self.httpd.daemon_threads = True
        self.url = f"http://{ip}:{self.httpd.server_address[1]}/{self.token}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.root, ignore_errors=True)
