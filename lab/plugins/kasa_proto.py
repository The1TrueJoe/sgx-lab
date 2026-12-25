"""TP-Link Kasa HS1xx legacy local protocol: TCP 9999, XOR autokey 171, 4-byte length prefix. No credentials."""
import ipaddress
import json
import socket
import struct
from concurrent.futures import ThreadPoolExecutor


def encrypt(s):
    key, out = 171, bytearray()
    for b in s.encode():
        key ^= b
        out.append(key)
    return struct.pack(">I", len(out)) + bytes(out)


def decrypt(b):
    key, out = 171, bytearray()
    for c in b:
        out.append(key ^ c)
        key = c
    return out.decode(errors="replace")


def send(ip, cmd, timeout=4):
    with socket.create_connection((ip, 9999), timeout=timeout) as s:
        s.sendall(encrypt(json.dumps(cmd)))
        hdr = b""
        while len(hdr) < 4:
            c = s.recv(4 - len(hdr))
            if not c:
                raise ConnectionError("short reply")
            hdr += c
        n = struct.unpack(">I", hdr)[0]
        buf = b""
        while len(buf) < n:
            c = s.recv(n - len(buf))
            if not c:
                break
            buf += c
    return json.loads(decrypt(buf))


def sysinfo(ip):
    return send(ip, {"system": {"get_sysinfo": {}}})["system"]["get_sysinfo"]


def relay(ip, on):
    return send(ip, {"system": {"set_relay_state": {"state": 1 if on else 0}}})


def _probe(ip):
    try:
        with socket.create_connection((ip, 9999), timeout=0.6):
            pass
        si = sysinfo(ip)
        return ip, si.get("alias"), si
    except Exception:
        return None


def discover(subnet):
    hosts = [str(h) for h in ipaddress.ip_network(subnet).hosts()]
    with ThreadPoolExecutor(64) as ex:
        return [r for r in ex.map(_probe, hosts) if r]


def find_alias(alias, subnet, last_ip=None):
    if last_ip:
        r = _probe(last_ip)
        if r and r[1] == alias:
            return last_ip
    for ip, a, _ in discover(subnet):
        if a == alias:
            return ip
    return None
