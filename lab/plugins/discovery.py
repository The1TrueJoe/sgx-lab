"""Discovery: where is a board right now."""
import ipaddress
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from . import Plugin, register
from .. import db


def _neigh():
    out = subprocess.run(["ip", "neigh", "show"], capture_output=True, text=True).stdout
    table = {}
    for line in out.splitlines():
        f = line.split()
        if "lladdr" in f and f[-1] not in ("FAILED", "INCOMPLETE"):
            table[f[f.index("lladdr") + 1].lower()] = f[0]
    return table


def ping(ip, wait=1):
    return subprocess.run(["ping", "-c1", f"-W{wait}", ip], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def sweep(subnet):
    hosts = [str(h) for h in ipaddress.ip_network(subnet).hosts()]
    with ThreadPoolExecutor(64) as ex:
        list(ex.map(lambda h: ping(h, 1), hosts))


def _remember(name, ip):
    db.conn().execute("INSERT INTO boxes(name, ip, last_seen) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET "
                      "ip=excluded.ip, last_seen=excluded.last_seen", (name, ip, time.time()))


@register("discovery", "mac-sweep")
class MacSweep(Plugin):
    """DHCP moves boards: find by MAC in the neighbor table, else after a ping sweep of `subnet`."""
    def locate(self):
        mac, subnet = self.conf["mac"].lower(), self.conf["subnet"]
        ip = _neigh().get(mac)
        if not (ip and ping(ip)):
            sweep(subnet)
            ip = _neigh().get(mac)
            ip = ip if ip and ping(ip) else None
        if ip:
            _remember(self.board["name"], ip)
        return ip


@register("discovery", "static")
class Static(Plugin):
    """A fixed address (or hostname)."""
    def locate(self):
        ip = self.conf["address"]
        if ping(ip):
            _remember(self.board["name"], ip)
            return ip
        return None
