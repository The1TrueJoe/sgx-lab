"""Sources: where kernels, modules and userspace come from. A source returns a local directory holding
one artifact for one side (base or candidate). Data only: nothing from an artifact runs on the lab host.

Params a job may carry (any of):
  cand_sha / base_sha             commit; each source finds its own workflow's run for it
  base_branch                     default base: the branch tip's newest successful run (default dev)
  runs: {<role>: {base: id, cand: id}}   explicit run ids per source role
  cand_run / base_run             shorthand for runs.userspace
  <role>_<side>_dir               a directory already on the lab host (under cache_dir)
"""
import fnmatch
import fcntl
import hashlib
import io
import json
import os
import shutil
import tarfile
import threading
import urllib.request
import zipfile
from . import Plugin, register
from ..config import CFG


class NotReady(Exception):
    """The CI run for this commit has not finished (or not started)."""


class Missing(Exception):
    pass


def _inside(base, target):
    return os.path.realpath(target).startswith(os.path.realpath(base) + os.sep)


def safe_extract_zip(zf, dest):
    for m in zf.infolist():
        if not _inside(dest, os.path.join(dest, m.filename)):
            raise Missing(f"unsafe path in zip: {m.filename}")
    zf.extractall(dest)


def safe_extract_tar(tf, dest, members=None, entries=None):
    sel = []
    for m in tf.getmembers() if entries is None else entries:
        name = m.name[2:] if m.name.startswith("./") else m.name
        if members and not any(name == x or name.startswith(x + "/") for x in members):
            continue
        if m.issym() or m.islnk():
            if os.path.isabs(m.linkname) or not _inside(dest, os.path.join(dest, os.path.dirname(m.name), m.linkname)):
                continue
        elif not (m.isfile() or m.isdir()):
            continue
        if not _inside(dest, os.path.join(dest, m.name)):
            continue
        sel.append(m)
    tf.extractall(dest, members=sel, filter="tar")


def deb_data(path):
    """The data.tar.* member of a .deb (an ar archive), as an open tarfile."""
    with open(path, "rb") as f:
        if f.read(8) != b"!<arch>\n":
            raise Missing(f"{path}: not a .deb")
        while True:
            h = f.read(60)
            if len(h) < 60:
                raise Missing(f"{path}: no data.tar member")
            name, size = h[:16].decode().strip().rstrip("/"), int(h[48:58])
            if name.startswith("data.tar"):
                return tarfile.open(fileobj=io.BytesIO(f.read(size)))
            f.seek(size + (size & 1), 1)


def extract_deb(path, dst, prefix, members=None):
    """Entries under prefix/ of a .deb's data -> dst, prefix stripped. Data only: no maintainer scripts."""
    pre = prefix.strip("/") + "/"
    with deb_data(path) as tf:
        keep = []
        for m in tf.getmembers():
            name = m.name[2:] if m.name.startswith("./") else m.name
            if not name.startswith(pre) or name == pre:
                continue
            m.name = name[len(pre):]
            if m.islnk():
                continue
            keep.append(m)
        safe_extract_tar(tf, dst, members, keep)


def pack(artdir, members, out_tgz, root, deb=None, deb_root="opt/sgx"):
    """Selected members of an artifact (a dir, a dir holding one tarball, or with deb=<glob> the tree under
    deb_root in the matching .deb) -> out_tgz under root/."""
    inner = [f for f in os.listdir(artdir) if f.endswith((".tar", ".tar.gz", ".tgz", ".tar.xz"))]
    work = out_tgz + ".d"
    shutil.rmtree(work, ignore_errors=True)
    dst = os.path.join(work, root)
    os.makedirs(dst)
    if deb:
        debs = sorted(f for f in os.listdir(artdir) if fnmatch.fnmatch(f, deb))
        if not debs:
            shutil.rmtree(work)
            raise Missing(f"{artdir}: no .deb matching {deb}")
        extract_deb(os.path.join(artdir, debs[-1]), dst, deb_root, members)
        with open(os.path.join(dst, "HEAD"), "w") as f:
            f.write(debs[-1][:-4] + "\n")
    elif inner:
        with tarfile.open(os.path.join(artdir, inner[0])) as tf:
            safe_extract_tar(tf, dst, members)
    else:
        for w in members or os.listdir(artdir):
            s = os.path.join(artdir, w)
            if os.path.isdir(s):
                shutil.copytree(s, os.path.join(dst, w), symlinks=True)
            elif os.path.exists(s):
                os.makedirs(os.path.dirname(os.path.join(dst, w)), exist_ok=True)
                shutil.copy2(s, os.path.join(dst, w))
    if not os.listdir(dst):
        shutil.rmtree(work)
        raise Missing(f"{artdir}: none of {members} in the artifact")
    with tarfile.open(out_tgz, "w:gz") as tf:
        tf.add(dst, arcname=root)
    head_p = os.path.join(dst, "HEAD")
    head = ""
    if os.path.exists(head_p):
        with open(head_p) as f:
            head = f.read().strip()
    shutil.rmtree(work)
    return head


def path_match(name, pats):
    """GitHub workflow `paths:` globs: ** crosses directories, * does not."""
    import re
    for pat in pats:
        if pat.startswith("!"):
            continue
        rx = re.escape(pat).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
        if re.fullmatch(rx, name) or (not pat.endswith("*") and name.startswith(pat.rstrip("/") + "/")):
            return True
    return False


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def cache_root():
    return os.path.join(CFG["cache_dir"], "art")


def cache_dir(repo, run_id, artifact):
    return os.path.join(cache_root(), repo.replace("/", "__"), str(run_id), artifact)


def cache_find(repo, artifact, sha=None, run_id=None, workflow=None):
    """A cached artifact by run id, or by commit (+workflow) from its .meta."""
    if run_id:
        d = cache_dir(repo, run_id, artifact)
        return d if os.path.exists(os.path.join(d, ".complete")) else None
    base = os.path.join(cache_root(), repo.replace("/", "__"))
    if not sha or not os.path.isdir(base):
        return None
    best = None
    for rid in os.listdir(base):
        d = os.path.join(base, rid, artifact)
        mp = os.path.join(d, ".meta.json")
        if os.path.exists(os.path.join(d, ".complete")) and os.path.exists(mp):
            m = json.load(open(mp))
            if m.get("head_sha", "").startswith(sha) and (not workflow or m.get("workflow") == workflow):
                if best is None or int(rid) > int(os.path.basename(os.path.dirname(best))):
                    best = d
    return best


def cache_store(repo, run, artifact, zip_path, workflow=None):
    d = cache_dir(repo, run["id"], artifact)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    with zipfile.ZipFile(zip_path) as zf:
        safe_extract_zip(zf, d)
    with open(os.path.join(d, ".meta.json"), "w") as f:
        json.dump({"repo": repo, "run": run["id"], "head_sha": run.get("head_sha"), "artifact": artifact,
                   "workflow": workflow, "branch": run.get("head_branch"), "event": run.get("event")}, f)
    open(os.path.join(d, ".complete"), "w").close()
    return d


class Source(Plugin):
    """conf from the board's sources.<role> block. fetch() -> (dir, info)."""
    def __init__(self, conf, board=None, role="userspace"):
        super().__init__(conf, board)
        self.role = role

    def local_dir(self, side, p):
        d = p.get(f"{self.role}_{side}_dir") or (p.get(f"{side}_art_dir") if self.role == "userspace" else None)
        if not d:
            return None
        d = os.path.realpath(d)
        if not d.startswith(os.path.realpath(CFG["cache_dir"]) + os.sep):
            raise Missing(f"{self.role}_{side}_dir must be under {CFG['cache_dir']}")
        return d


@register("source", "github-actions")
class GitHubActions(Source):
    """conf: repo, workflow, artifact, branch (base default). Uses the token when there is one; without it,
    only artifacts already in the cache (tools/stage-artifact.sh puts them there)."""
    def run_id(self, side, p):
        r = (p.get("runs") or {}).get(self.role, {}).get(side)
        if r is None and self.role == "userspace":
            r = p.get(f"{side}_run")
        if r is None and self.board:       # another artifact of the userspace source's workflow: same run
            us = (self.board.get("sources") or {}).get("userspace") or {}
            if us.get("workflow") == self.conf.get("workflow") and us.get("repo", CFG["repo"]) == self.conf.get("repo", CFG["repo"]):
                r = p.get(f"{side}_run")
        return r

    def fetch(self, side, p):
        loc = self.local_dir(side, p)
        if loc:
            return loc, {"run": None, "sha": p.get(f"{side}_sha", "local"), "source": "local dir"}
        repo, wf, art = self.conf.get("repo", CFG["repo"]), self.conf["workflow"], self.conf["artifact"]
        rid, sha = self.run_id(side, p), p.get(f"{side}_sha")
        d = cache_find(repo, art, sha=sha, run_id=rid, workflow=wf) if (rid or sha) else None
        if d:
            m = json.load(open(os.path.join(d, ".meta.json")))
            return d, {"run": m["run"], "sha": m["head_sha"], "source": f"{repo} {wf} (cached)"}
        from ..github import GH, GitHubError
        try:
            gh = GH()
        except GitHubError as e:
            raise Missing(f"{art} for {side} is not cached and there is no GitHub token ({e})")
        run = self._find_run(gh, repo, wf, side, rid, sha, p)
        d = cache_find(repo, art, run_id=run["id"])
        if not d:
            arts = gh.get(f"/repos/{repo}/actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
            a = next((x for x in arts if x["name"] == art), None)
            if not a or a.get("expired"):
                raise Missing(f"run {run['id']} has no (unexpired) artifact {art}")
            os.makedirs(cache_root(), exist_ok=True)
            # jobs resolve in parallel (a PR's gate and bench at once): one download per artifact
            with open(os.path.join(cache_root(), f".lock-{a['id']}"), "w") as lk:
                fcntl.flock(lk, fcntl.LOCK_EX)
                d = cache_find(repo, art, run_id=run["id"])
                if not d:
                    z = os.path.join(cache_root(), f".dl-{a['id']}-{os.getpid()}-{threading.get_ident()}.zip")
                    try:
                        gh.download(a["archive_download_url"], z)     # streamed to disk
                        d = cache_store(repo, run, art, z, wf)
                    finally:
                        if os.path.exists(z):
                            os.unlink(z)
        return d, {"run": run["id"], "sha": run["head_sha"], "source": f"{repo} {wf}"}

    def _conflict_check(self, gh, repo, p):
        """GitHub runs no pull_request workflow on a PR that conflicts with its base: say so instead of waiting."""
        pr = p.get("pr")
        if not pr:
            return
        try:
            st = gh.get(f"/repos/{repo}/pulls/{int(pr)}").get("mergeable_state")
        except Exception:
            return
        if st == "dirty":
            raise Missing("no CI build: the PR conflicts with its base, so GitHub runs no PR workflows on it; "
                          "merge the base into the branch")

    def _same_paths_run(self, gh, repo, wf, sha, p):
        """A commit the workflow's `paths:` filter skipped has no run: use the newest successful run on the base
        branch whose commit differs from this one only outside those paths (the build would be identical)."""
        from urllib.parse import quote
        pats = self._workflow_paths(gh, repo, wf, sha)
        if not pats:
            return None
        br = p.get("base_branch") or self.conf.get("branch", "dev")
        runs = gh.get(f"/repos/{repo}/actions/workflows/{quote(wf)}/runs?branch={quote(br)}&status=success&per_page=8")
        for r in runs.get("workflow_runs", []):
            if r["event"] not in ("push", "workflow_dispatch", "schedule"):
                continue
            try:
                cmp = gh.get(f"/repos/{repo}/compare/{r['head_sha']}...{sha}?per_page=100")
            except Exception:
                continue
            files = [f["filename"] for f in cmp.get("files", [])]
            if len(files) >= 100 or cmp.get("status") == "diverged" and not files:
                continue
            if not any(path_match(f, pats) for f in files):
                return r
        return None

    def _workflow_paths(self, gh, repo, wf, sha):
        import base64
        import yaml
        try:
            c = gh.get(f"/repos/{repo}/contents/.github/workflows/{wf}?ref={sha}")
            doc = yaml.safe_load(base64.b64decode(c["content"]))
        except Exception:
            return None
        on = doc.get(True, doc.get("on")) or {}
        out = []
        for ev in ("push", "pull_request"):
            e = on.get(ev) if isinstance(on, dict) else None
            if not isinstance(e, dict) or not e.get("paths"):
                return None            # an event with no filter builds every commit: nothing to reuse
            out += e["paths"]
        return out

    def _find_run(self, gh, repo, wf, side, rid, sha, p):
        from urllib.parse import quote
        if rid:
            return gh.get(f"/repos/{repo}/actions/runs/{int(rid)}")
        if sha:
            runs = gh.get(f"/repos/{repo}/actions/runs?head_sha={quote(sha)}&per_page=50").get("workflow_runs", [])
            # a pull_request run's path is ".github/workflows/<wf>@refs/pull/<n>/merge"
            mine = [r for r in runs if r["path"].split("@")[0].endswith("/" + wf)]
            if not mine:
                same = self._same_paths_run(gh, repo, wf, sha, p)
                if same:
                    return same
                self._conflict_check(gh, repo, p)
                raise NotReady(f"no {wf} run for {sha[:8]} yet")
            ok = [r for r in mine if r["status"] == "completed" and r["conclusion"] == "success"]
            if ok:
                return max(ok, key=lambda r: r["id"])
            if any(r["status"] != "completed" for r in mine):
                raise NotReady(f"{wf} for {sha[:8]} still running")
            raise Missing(f"{wf} for {sha[:8]} did not succeed")
        if side == "base":
            br = p.get("base_branch") or self.conf.get("branch", "dev")
            runs = gh.get(f"/repos/{repo}/actions/workflows/{quote(wf)}/runs?branch={quote(br)}&status=success&per_page=5")
            rs = [r for r in runs.get("workflow_runs", []) if r["event"] in ("push", "workflow_dispatch", "schedule")]
            if not rs:
                raise Missing(f"no successful {wf} run on {br}")
            return rs[0]
        raise Missing("no candidate given (pr, cand_sha or a run id)")


@register("source", "local")
class Local(Source):
    """conf: base, cand (directories under cache_dir), or per-job <role>_<side>_dir params."""
    def fetch(self, side, p):
        d = self.local_dir(side, p) or self.conf.get(side)
        if not d or not os.path.isdir(d):
            raise Missing(f"no local {self.role} dir for {side}")
        return d, {"run": None, "sha": p.get(f"{side}_sha", "local"), "source": "local"}


@register("source", "release")
class Release(Source):
    """conf: repo, tag (or params <role>_<side>_tag), asset. Anonymous download of a public release asset."""
    def fetch(self, side, p):
        repo = self.conf["repo"]
        tag = p.get(f"{self.role}_{side}_tag") or self.conf.get(f"{side}_tag") or self.conf.get("tag")
        d = os.path.join(cache_root(), repo.replace("/", "__"), f"release-{tag}", self.conf["asset"])
        if not os.path.exists(os.path.join(d, ".complete")):
            os.makedirs(d, exist_ok=True)
            rel = json.load(urllib.request.urlopen(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", timeout=60))
            a = next((x for x in rel["assets"] if x["name"] == self.conf["asset"]), None)
            if not a:
                raise Missing(f"{repo} {tag} has no asset {self.conf['asset']}")
            with urllib.request.urlopen(a["browser_download_url"], timeout=600) as r, \
                    open(os.path.join(d, a["name"]), "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            open(os.path.join(d, ".complete"), "w").close()
        return d, {"run": None, "sha": tag, "source": f"{repo} release {tag}"}
