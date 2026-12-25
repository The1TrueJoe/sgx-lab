"""Encrypted credential store: one age file per secret in secrets_dir, never in git.

The owner types values in (`sgx-lab secret set NAME`, no echo). The service decrypts on use
and never logs a value. The identity file is 0600 and readable only by the sgxlab user.
"""
import getpass
import os
import re
import subprocess
from .config import CFG

NAME = re.compile(r"^[a-z0-9][a-z0-9_./-]{0,80}$")


def _path(name):
    if not NAME.match(name) or ".." in name:
        raise ValueError(f"bad secret name {name!r}")
    return os.path.join(CFG["secrets_dir"], name.replace("/", "__") + ".age")


def recipient():
    ident = CFG["identity"]
    return subprocess.run(["age-keygen", "-y", ident], capture_output=True, text=True, check=True).stdout.strip()


def init():
    ident = CFG["identity"]
    os.makedirs(os.path.dirname(ident), mode=0o700, exist_ok=True)
    os.makedirs(CFG["secrets_dir"], mode=0o700, exist_ok=True)
    if not os.path.exists(ident):
        old = os.umask(0o077)
        try:
            subprocess.run(["age-keygen", "-o", ident], check=True, capture_output=True)
        finally:
            os.umask(old)
    return recipient()


def set_interactive(name):
    v = getpass.getpass(f"value for {name} (not echoed): ")
    if not v:
        raise SystemExit("empty: nothing stored")
    put(name, v)


def put(name, value):
    p = _path(name)
    subprocess.run(["age", "-r", recipient(), "-o", p], input=value.encode(), check=True)
    os.chmod(p, 0o600)


def get(name, default=None):
    p = _path(name)
    if not os.path.exists(p):
        return default
    r = subprocess.run(["age", "-d", "-i", CFG["identity"], p], capture_output=True, check=True)
    return r.stdout.decode().rstrip("\n")


def names():
    d = CFG["secrets_dir"]
    if not os.path.isdir(d):
        return []
    return sorted(f[:-4].replace("__", "/") for f in os.listdir(d) if f.endswith(".age"))


def delete(name):
    os.unlink(_path(name))
