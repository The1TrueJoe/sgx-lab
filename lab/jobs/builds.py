"""Base and candidate builds for a job: fetched lab side through the board's source plugins before a board
is leased, packed small for the board's tmpfs."""
import json
import os
from .. import db, inventory
from ..plugins import sources


def resolve_userspace(job, sides=("base", "cand")):
    src = inventory.source(job.b, "userspace")
    members = src.conf.get("members", ["lib", "HEAD"])
    out = {}
    for side in sides:
        d, info = src.fetch(side, job.params)
        tgz = os.path.join(job.dir, f"kit-{side}.tgz")
        head = sources.pack(d, members, tgz, f"kit-{side}")
        out[side] = dict(info, head=head or "?", tgz=tgz)
        job.log(f"{side}: userspace {info['source']} run {info['run']} {str(info['sha'])[:8]} ({head})")
    job.params["builds"] = {k: {x: v.get(x) for x in ("run", "sha", "head", "source")} for k, v in out.items()}
    db.conn().execute("UPDATE jobs SET params=? WHERE id=?", (json.dumps(job.params), job.id))
    return out


def resolve_kernel(job, side):
    src = inventory.source(job.b, "kernel")
    d, info = src.fetch(side, job.params)
    job.log(f"{side} kernel: {info['source']} run {info['run']} {str(info['sha'])[:8]}")
    return d, info


def push(job, builds):
    for side, k in builds.items():
        job.box.push_tar(k["tgz"], job.bdir)
        job.log(f"kit-{side} staged in board tmpfs ({os.path.getsize(k['tgz']) // 1024} KiB)")
