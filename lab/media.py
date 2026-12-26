"""Captures of real apps on the candidate build, published for the project site as assets of a rolling
prerelease plus a media.json manifest.

lab.yaml: capture: {core, box, branch (dev), repo, tag (lab-data-media), slots [...], hour_utc (3), tags (true)}.
A slot's frames are published only when its run had no GPU timeout, page fault or reset. Files are replaced in
place each run, one per slot (<slot>.webp or .png; clip.webp). Nothing in a file or the manifest names a board
or an address: only the inventory's public name."""
import json
import os
import shutil
import struct
import subprocess
import time
import zlib
from . import db, inventory
from .config import CFG

# slot -> (title, alt, caption with {w}x{h}, {fps} and {secs})
SLOTS = {
    "glmark2": ("glmark2", "glmark2's ideas scene: a lit 3D scene rendered by the GPU",
                "glmark2's ideas scene at {w}x{h}: {fps} FPS."),
    "jellyfish": ("glmark2 jellyfish", "glmark2's jellyfish scene: a translucent jellyfish in a dark blue sea",
                  "glmark2's jellyfish scene at {w}x{h}: {fps} FPS."),
    "supertuxkart": ("SuperTuxKart", "SuperTuxKart 1.4 racing on the lighthouse track",
                     "SuperTuxKart 1.4 on its OpenGL 3.1 forward renderer at {w}x{h}: {fps} FPS."),
    "webgl2": ("WebGL 2 in Firefox", "Firefox showing a WebGL 2 scene drawn on the GPU",
               "Firefox ESR drawing WebGL 2 at {w}x{h}: {fps} FPS."),
    "clip": ("Moving picture", "A short clip of glmark2's jellyfish scene moving",
             "glmark2's jellyfish scene, {w}x{h}, about {secs} s of frames read back from the GPU."),
}
CTYPES = {"webp": "image/webp", "png": "image/png", "json": "application/json"}


def conf():
    return CFG.get("capture") or {}


def read_meta(path):
    out = {}
    if os.path.exists(path):
        for line in open(path):
            k, _, v = line.strip().partition("=")
            out[k] = v
    return out


def png(rgba_bottom_up, w, h):
    """An RGBA PNG from rows stored bottom-up (what a GL readback gives)."""
    rows = [rgba_bottom_up[y * w * 4:(y + 1) * w * 4] for y in range(h - 1, -1, -1)]
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def have(tool):
    return shutil.which(tool) is not None


def still(rgba, w, h, dest_base):
    """Write dest_base.webp (ImageMagick + libwebp when installed) or dest_base.png; the path."""
    if have("convert"):
        raw = dest_base + ".rgba"
        with open(raw, "wb") as f:
            f.write(rgba)
        out = dest_base + ".webp"
        r = subprocess.run(["convert", "-size", f"{w}x{h}", "-depth", "8", f"rgba:{raw}", "-flip", "-quality", "85", out],
                           capture_output=True)
        os.unlink(raw)
        if r.returncode == 0 and os.path.exists(out):
            return out
    out = dest_base + ".png"
    with open(out, "wb") as f:
        f.write(png(rgba, w, h))
    return out


def clip(frames_path, n, w, h, ms, dest):
    """An animated WebP from n raw frames (needs ImageMagick and img2webp); None without them."""
    if not (have("convert") and have("img2webp")):
        return None
    fs, tmp = w * h * 4, dest + ".d"
    os.makedirs(tmp, exist_ok=True)
    try:
        with open(frames_path, "rb") as f:
            data = f.read()
        files = []
        for i in range(n):
            raw = f"{tmp}/{i:03d}.rgba"
            with open(raw, "wb") as f:
                f.write(data[i * fs:(i + 1) * fs])
            out = f"{tmp}/{i:03d}.png"
            r = subprocess.run(["convert", "-size", f"{w}x{h}", "-depth", "8", f"rgba:{raw}", "-flip", out], capture_output=True)
            os.unlink(raw)
            if r.returncode == 0:
                files.append(out)
        if len(files) < 2:
            return None
        r = subprocess.run(["img2webp", "-lossy", "-q", "60", "-d", str(max(40, ms)), "-loop", "0"] + files + ["-o", dest],
                           capture_output=True)
        return dest if r.returncode == 0 and os.path.exists(dest) else None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def build(job, outdir):
    """Files and manifest entries from a finished capture job's out/cap/<slot>/ dirs: ({name: bytes}, [entries], [notes])."""
    c = conf()
    b = inventory.box(job.b["name"])
    ref, sha = job.params.get("ref") or c.get("branch", "dev"), str(job.params.get("cand_sha", ""))[:8]
    limits = {"still": 3 * 1024 * 1024, "clip": 4 * 1024 * 1024}
    files, entries, notes = {}, [], []
    root = os.path.join(job.dir, "out", "cap")
    for slot in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        d = os.path.join(root, slot)
        if slot not in SLOTS:
            continue
        meta, health = read_meta(f"{d}/meta"), read_meta(f"{d}/health")
        bad = {k: v for k, v in health.items() if v not in ("0", "")}
        if bad:
            notes.append(f"{slot}: not published, GPU events during the run {bad}")
            continue
        if not meta.get("frames") or int(meta["frames"]) < 1:
            notes.append(f"{slot}: no frames")
            continue
        w, h, n, fps = int(meta["w"]), int(meta["h"]), int(meta["frames"]), float(meta.get("fps") or 0)
        ms = 100
        if os.path.exists(f"{d}/clip.ms"):
            with open(f"{d}/clip.ms") as f:
                ms = int(f.read().strip() or 100)
        title, alt, cap = SLOTS[slot]
        if slot == "clip":
            path = clip(f"{d}/clip.rgba", min(n, 40), w, h, ms, os.path.join(outdir, "clip.webp"))
            kind = "clip"
        else:
            with open(f"{d}/still.rgba", "rb") as f:
                path = still(f.read(), w, h, os.path.join(outdir, slot))
            kind = "still"
        if not path:
            notes.append(f"{slot}: no encoder (install imagemagick and webp on the lab host)")
            continue
        if os.path.getsize(path) > limits[kind]:
            notes.append(f"{slot}: {os.path.getsize(path)} B is over the {limits[kind]} B cap")
            continue
        name = os.path.basename(path)
        with open(path, "rb") as f:
            files[name] = f.read()
        fps_txt = f"{fps:g} FPS" if fps and slot != "clip" else ""
        e = {"file": name, "slot": slot, "title": title, "alt": alt,
             "caption": cap.format(w=w, h=h, fps=f"{fps:g}", secs=round(min(n, 40) * ms / 1000)),
             "taken": ", ".join(x for x in (f"{ref} {sha}".strip(), b["public_name"], fps_txt) if x),
             "sha": sha, "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "width": w, "height": h}
        if fps and slot != "clip":
            e["fps"] = fps
        if slot == "clip":
            e["clip"] = True
        entries.append(e)
    return files, entries, notes


def merge(core, entries):
    d = db.gh_get(f"capture:{core}") or {"frames": {}}
    for e in entries:
        d["frames"][e["slot"]] = e
    db.gh_set(f"capture:{core}", d)
    return {"generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "frames": list(d["frames"].values())}


def publish(files, manifest, gh=None):
    c = conf()
    from .github import GH
    gh = gh or GH()
    tag = c.get("tag", "lab-data-media")
    for name, data in files.items():
        gh.upload_asset(c["repo"], tag, name, data, CTYPES.get(name.rsplit(".", 1)[-1], "application/octet-stream"))
    return gh.upload_asset(c["repo"], tag, "media.json", json.dumps(manifest, indent=1).encode())


def scan(gh):
    """One capture a day on the branch head (after hour_utc), and one for each new release tag."""
    c = conf()
    if not (c and c.get("core") and c.get("box")):
        return
    from .service import queue
    if db.q("SELECT id FROM jobs WHERE type='capture' AND status IN ('queued','resolving','waiting-box','running','cancelling')"):
        return
    repo, br, now = c.get("repo_src", CFG["repo"]), c.get("branch", "dev"), time.time()
    due, ref = None, None
    last = db.gh_get("capture-last") or {"t": 0, "tags": []}
    if c.get("tags", True):
        for t in gh.get(f"/repos/{repo}/tags?per_page=5"):
            if t["name"] not in last["tags"] and t["name"].startswith("v"):
                due, ref = t["commit"]["sha"], t["name"]
                break
    if not due and time.gmtime(now).tm_hour >= int(c.get("hour_utc", 3)) and now - last["t"] > 22 * 3600:
        due, ref = gh.get(f"/repos/{repo}/commits/{br}")["sha"], br
    if not due:
        return
    if ref != br:
        last["tags"].append(ref)
    else:
        last["t"] = now
    db.gh_set("capture-last", last)
    jid = queue("capture", core=c["core"], box=c["box"], params={"cand_sha": due, "ref": ref, "base_branch": br, "repo": repo,
                "slots": c.get("slots")}, requester="capture schedule")
    db.event(f"capture: {ref} {due[:8]} -> job {jid}", job_id=jid)
