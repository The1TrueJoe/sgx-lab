#!/usr/bin/env python3
"""guard.py [--words FILE] [paths...]: fail if tracked files carry site data: MAC addresses, IPv4
addresses or hostnames that are not documentation values, or any word from FILE (one per line; a site's
private words, kept outside the repo). CI runs it without --words; maintainers run it with theirs."""
import ipaddress
import re
import subprocess
import sys

MAC = re.compile(r"\b(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b")
IP = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(/\d{1,2})?(?![\w.])")
MDNS = re.compile(r"\b[\w-]+\.local\b(?!\s*\()")
DOC_NETS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "127.0.0.0/8",
                                               "0.0.0.0/32")]
GENERIC = {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "0.0.0.0", "127.0.0.0/8"}
SKIP = ("tools/guard.py",)


def ip_ok(addr, mask):
    if (addr + (mask or "")) in GENERIC:
        return True
    try:
        a = ipaddress.ip_address(addr)
    except ValueError:
        return True                 # not an address (a version string)
    return any(a in n for n in DOC_NETS)


def main():
    args = sys.argv[1:]
    words = []
    if args[:1] == ["--words"]:
        words = [w.strip() for w in open(args[1]) if w.strip() and not w.startswith("#")]
        args = args[2:]
    files = args or subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], capture_output=True, text=True, check=True).stdout.split()
    wre = re.compile("|".join(rf"(?<![\w-]){re.escape(w)}(?![\w-])" for w in words), re.I) if words else None
    bad = 0
    for f in files:
        if f.startswith(SKIP):
            continue
        try:
            text = open(f, encoding="utf-8").read()
        except (UnicodeDecodeError, IsADirectoryError, FileNotFoundError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            hits = [m for m in MAC.findall(line) if not m.lower().startswith("02:00:00")]
            hits += [a + (m or "") for a, m in IP.findall(line) if not ip_ok(a, m)]
            hits += [m for m in MDNS.findall(line) if m not in ("lab.local",)]
            if wre:
                hits += wre.findall(line)
            for h in hits:
                print(f"{f}:{n}: site data: {h}")
                bad += 1
    if bad:
        print(f"{bad} finding(s): keep site data in the local inventory and lab.yaml, not in the repo")
        return 1
    print(f"guard: {len(files)} files clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
