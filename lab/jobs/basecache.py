"""Base results for gates, kept by what produced them: a gate runs only the candidate for a list whose base
kit already has results on this board, kernel and dEQP build (deqp-direct suites; job param base_cache: false
turns it off). The board checks a cached list names exactly the cases it is about to run, and the cases that
differ are rerun twice on both kits as always, so a stale or flaky base result is not trusted by itself.
Stored per key under <cache_dir>/gate-base/<key>/<list>.csv, once the board's log shows the list clean."""
import hashlib
import os
import re
import shutil
import tarfile
import time
from ..config import CFG

KEEP = 12
KEYS = ("KITDIR", "ROOT", "MOD", "FILTER", "SETUP")
LINE = re.compile(r"^== (\S+)-base: (\d+) results, .*crashes 0, .* 0 oopses\s*$")


def kit_digest(tgz):
    """What is in a kit, not when it was built: member names and bytes, HEAD (the commit) left out."""
    h = hashlib.sha256()
    with tarfile.open(tgz) as tf:
        for m in sorted((m for m in tf if m.isfile() and os.path.basename(m.name) != "HEAD"), key=lambda m: m.name):
            h.update(m.name.encode() + b"\0")
            f = tf.extractfile(m)
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def root():
    return os.path.join(CFG["cache_dir"], "gate-base")


def enabled(job, kits):
    return job.params.get("base_cache") is not False and list(kits) == ["base", "cand"]


def key(job, suite, env):
    """The key of a suite's base results, or None when they cannot be told apart safely."""
    if not getattr(suite, "base_cache", False):
        return None
    digs = sorted(f"{k}={v['digest']}" for k, v in job.builds.items() if k.endswith("base") and v.get("digest"))
    if not digs:
        return None
    probe = job.box.out(f"uname -r; ls -ln {env['ROOT']}/deqp-{env['MOD']} 2> /dev/null", timeout=30).split("\n")
    if len(probe) < 2 or not probe[1].strip():
        return None
    parts = [job.b["name"], *probe[:2], *(f"{k}={env.get(k, '')}" for k in KEYS), *digs]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:24]


def load(job, suite, env, kits):
    """Push the cached lists to the board; env gets BASE_CACHE. Returns the lists found."""
    job.base_key, hit = None, []
    if not enabled(job, kits):
        return hit
    try:
        job.base_key = key(job, suite, env)
    except Exception as e:
        job.log(f"base cache: no key ({e})", "warn")
    if not job.base_key:
        return hit
    d = os.path.join(root(), job.base_key)
    have = [n for n in suite.lists(job) if os.path.exists(os.path.join(d, n + ".csv"))]
    if have:
        job.box.run(f"mkdir -p {job.bdir}/cache", timeout=30, check=True)
        for n in have:
            job.box.push(os.path.join(d, n + ".csv"), f"{job.bdir}/cache/{n}-base.csv")
        env["BASE_CACHE"] = f"{job.bdir}/cache"
        os.utime(d)
        job.log(f"base cache {job.base_key}: {', '.join(have)} (base runs skipped when the case list matches)")
    return hit or have


def store(job, suite):
    """Base lists this job ran clean go into the cache, on success and on a timeout or a stop alike."""
    k = getattr(job, "base_key", None)
    if not k:
        return []
    logp = os.path.join(job.dir, "board.log")
    log = open(logp, errors="replace").read() if os.path.exists(logp) else ""
    d, saved = os.path.join(root(), k), []
    for line in log.splitlines():
        m = LINE.match(line)
        src = m and os.path.join(job.dir, "out", f"{m.group(1)}-base", "results.csv")
        if not m or m.group(1) not in suite.lists(job) or not os.path.exists(src):
            continue
        if os.path.exists(os.path.join(job.dir, "out", f"{m.group(1)}-scope.txt")):
            continue                                   # the base ran on a subset
        os.makedirs(d, exist_ok=True)
        tmp = os.path.join(d, f".{m.group(1)}.{os.getpid()}")
        shutil.copyfile(src, tmp)
        os.replace(tmp, os.path.join(d, m.group(1) + ".csv"))
        saved.append(m.group(1))
    if saved:
        job.log(f"base cache {k}: kept {', '.join(saved)}")
        prune()
    return saved


def prune():
    ds = sorted((os.path.join(root(), n) for n in os.listdir(root())), key=os.path.getmtime, reverse=True)
    for d in ds[KEEP:]:
        shutil.rmtree(d, ignore_errors=True)
