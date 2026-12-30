"""Base and candidate builds for a job: fetched lab side through the board's source plugins before a board
is leased, packed small for the board's tmpfs."""
import json
import os
from .. import db, inventory
from . import basecache
from ..plugins import sources


def kit_key(role, side):
    """Board dir kit-<key>: the userspace kit is kit-base/kit-cand, a suite's own source kit-<role>-<side>."""
    return side if role == "userspace" else f"{role}-{side}"


def resolve_userspace(job, sides=("base", "cand"), roles=()):
    out = {}
    for role in ["userspace"] + [r for r in dict.fromkeys(roles) if r != "userspace"]:
        src = inventory.source(job.b, role)
        members = src.conf.get("members", ["lib", "HEAD"])
        for side in sides:
            key = kit_key(role, side)
            d, info = src.fetch(side, job.params)
            tgz = os.path.join(job.dir, f"kit-{key}.tgz")
            head = sources.pack(d, members, tgz, f"kit-{key}", src.conf.get("deb"), src.conf.get("deb_root", "opt/sgx"))
            out[key] = dict(info, head=head or "?", tgz=tgz, digest=basecache.kit_digest(tgz) if side == "base" else None)
            job.log(f"{side}: {role} {info['source']} run {info['run']} {str(info['sha'])[:8]} ({head})")
    job.params["builds"] = {k: {x: v.get(x) for x in ("run", "sha", "head", "source", "digest")} for k, v in out.items()}
    db.conn().execute("UPDATE jobs SET params=? WHERE id=?", (json.dumps(job.params), job.id))
    return out


def resolve_kernel(job, side):
    src = inventory.source(job.b, "kernel")
    d, info = src.fetch(side, job.params)
    job.log(f"{side} kernel: {info['source']} run {info['run']} {str(info['sha'])[:8]}")
    return d, info


def push(job, builds):
    """Kits into the board's tmpfs. On a small-RAM board (job.kit_serial) the scripts unpack one at a time
    (kit_use in lab/box/common.sh), so two kits are never extracted together; the tarballs are streamed from
    the lab when the board can reach it (job.stream_kits), else they stay in tmpfs."""
    if getattr(job, "kit_serial", False) and getattr(job, "stream_kits", lambda b: False)(builds):
        return
    for side, k in builds.items():
        if getattr(job, "kit_serial", False):
            job.box.push(k["tgz"], f"{job.bdir}/kit-{side}.tgz")
            job.log(f"kit-{side} staged as a tarball ({os.path.getsize(k['tgz']) // 1024} KiB); unpacked on use")
        else:
            job.box.push_tar(k["tgz"], job.bdir)
            job.log(f"kit-{side} staged in board tmpfs ({os.path.getsize(k['tgz']) // 1024} KiB)")
