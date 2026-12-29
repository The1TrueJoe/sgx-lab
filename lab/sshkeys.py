"""Public keys that may log in to the lab (the service user's authorized_keys), and the lab's own public
key for boards. Public keys only: nothing here reads or returns private key material."""
import base64
import binascii
import fcntl
import hashlib
import os
import struct
from .config import CFG

TYPES = ("ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
         "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com")


def auth_path():
    return CFG.get("authorized_keys") or os.path.expanduser("~/.ssh/authorized_keys")


def parse(line):
    """(type, blob, comment) of one public key line, or None. Key options are not accepted."""
    parts = line.strip().split(None, 2)
    if len(parts) < 2 or parts[0] not in TYPES:
        return None
    try:
        blob = base64.b64decode(parts[1], validate=True)
        n = struct.unpack("!I", blob[:4])[0]
        if blob[4:4 + n].decode() != parts[0]:
            return None
    except (binascii.Error, struct.error, UnicodeDecodeError):
        return None
    return parts[0], blob, (parts[2] if len(parts) > 2 else "")


def fingerprint(blob):
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def _lines():
    try:
        with open(auth_path()) as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def writable():
    p = auth_path()
    return os.access(p, os.W_OK) if os.path.exists(p) else os.access(os.path.dirname(p), os.W_OK)


def listing():
    out = []
    for ln in _lines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        k = parse(s)
        # a line with key options or an unknown type is listed but never edited here
        out.append({"type": k[0], "fingerprint": fingerprint(k[1]), "comment": k[2], "line": s[:40]} if k else
                   {"type": "other", "fingerprint": None, "comment": "", "line": s[:40] + "..."})
    return out


def _write(lines):
    p = auth_path()
    try:
        with open(p, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            f.truncate()
            f.write("".join(x + "\n" for x in lines))
    except OSError as e:
        raise PermissionError(f"cannot write {p}: {e.strerror}") from e


def add(text, comment=""):
    s = (text or "").strip()
    if "\n" in s or "PRIVATE" in s:
        raise ValueError("paste one public key line (ssh-ed25519 AAAA... comment)")
    k = parse(s)
    if not k:
        raise ValueError("not a public key line (types: " + ", ".join(TYPES[:5]) + " ...)")
    comment = " ".join((comment or k[2]).split())[:80]
    fp = fingerprint(k[1])
    if any(x["fingerprint"] == fp for x in listing()):
        raise ValueError("that key is already authorized")
    lines = _lines() + [f"{k[0]} {base64.b64encode(k[1]).decode()}" + (f" {comment}" if comment else "")]
    _write(lines)
    return {"fingerprint": fp, "type": k[0], "comment": comment}


def remove(fp):
    keep, gone, left = [], None, 0
    for ln in _lines():
        k = parse(ln) if ln.strip() and not ln.lstrip().startswith("#") else None
        if k and fingerprint(k[1]) == fp:
            gone = {"fingerprint": fp, "type": k[0], "comment": k[2]}
            continue
        keep.append(ln)
        left += 1 if k or (ln.strip() and not ln.lstrip().startswith("#")) else 0
    if not gone:
        raise KeyError("no such key")
    if left == 0:
        raise ValueError("that is the last key: removing it would lock everyone out")
    _write(keep)
    return gone


def lab_key():
    """The lab's own public key (what boards authorize), from the .pub file next to the private key."""
    p = CFG["ssh_key"] + ".pub"
    try:
        with open(p) as f:
            k = parse(f.read())
    except FileNotFoundError:
        return None
    return {"type": k[0], "fingerprint": fingerprint(k[1]), "comment": k[2],
            "public": f"{k[0]} {base64.b64encode(k[1]).decode()} {k[2]}".strip()} if k else None
