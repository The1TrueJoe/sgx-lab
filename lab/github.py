"""Minimal GitHub REST client (urllib). Token from the age store: github-token."""
import json
import time
import urllib.error
import urllib.request
from . import secrets

API = "https://api.github.com"
EXP_HDR = "github-authentication-token-expiration"   # sent for tokens that expire


class GitHubError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class GH:
    def __init__(self, token=None):
        self.token = token or secrets.get("github-token")
        if not self.token:
            raise GitHubError("no github-token in the store (docs/credentials.md)")
        self.remaining = None

    def req(self, method, path, body=None, accept="application/vnd.github+json", raw=False, timeout=60):
        url = path if path.startswith("http") else API + path
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(url, data=data, method=method)
        r.add_header("Authorization", f"Bearer {self.token}")
        r.add_header("Accept", accept)
        r.add_header("X-GitHub-Api-Version", "2022-11-28")
        r.add_header("User-Agent", "sgx-lab")
        if data:
            r.add_header("Content-Type", "application/json")
        for attempt in range(3):
            try:
                with urllib.request.urlopen(r, timeout=timeout) as resp:
                    self.remaining = resp.headers.get("X-RateLimit-Remaining")
                    self._note_expiry(resp.headers.get(EXP_HDR))
                    b = resp.read()
                    if raw:
                        return b
                    return json.loads(b) if b else None
            except urllib.error.HTTPError as e:
                if e.code in (502, 503, 504) and attempt < 2:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise GitHubError(f"{method} {path}: {e.code} {e.read()[:300]!r}") from e
            except urllib.error.URLError as e:
                if attempt < 2:
                    time.sleep(5)
                    continue
                raise GitHubError(f"{method} {path}: {e}") from e

    def upload_asset(self, repo, tag, name, data, ctype="application/json"):
        """Replace asset NAME on release TAG (a prerelease, created if missing); the public download URL."""
        try:
            rel = self.get(f"/repos/{repo}/releases/tags/{tag}")
        except GitHubError as e:
            if " 404 " not in str(e):
                raise
            rel = self.req("POST", f"/repos/{repo}/releases", {"tag_name": tag, "name": tag, "prerelease": True,
                           "body": "Rolling data release published by the lab. Not a software release."})
        for a in rel.get("assets", []):
            if a["name"] == name:
                self.req("DELETE", f"/repos/{repo}/releases/assets/{a['id']}")
        url = f"https://uploads.github.com/repos/{repo}/releases/{rel['id']}/assets?name={name}"
        r = urllib.request.Request(url, data=data, method="POST")
        r.add_header("Authorization", f"Bearer {self.token}")
        r.add_header("Accept", "application/vnd.github+json")
        r.add_header("Content-Type", ctype)
        r.add_header("User-Agent", "sgx-lab")
        try:
            with urllib.request.urlopen(r, timeout=120) as resp:
                out = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise GitHubError(f"upload {name}: {e.code} {e.read()[:300]!r}") from e
        return out.get("browser_download_url")

    def _note_expiry(self, v):
        if v and v != getattr(self, "_exp", None):
            self._exp = v
            from . import db
            db.gh_set("token-expires", v)

    def get(self, path):
        return self.req("GET", path)

    def download(self, url, dest, timeout=600):
        """Artifact zip download. GitHub answers with a redirect to signed blob storage, which refuses a
        request that still carries the token (urllib forwards it): follow it by hand, without the token."""
        r = urllib.request.Request(url)
        r.add_header("Authorization", f"Bearer {self.token}")
        r.add_header("Accept", "application/vnd.github+json")
        r.add_header("User-Agent", "sgx-lab")
        try:
            resp = urllib.request.build_opener(_NoRedirect).open(r, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code not in (301, 302, 303, 307, 308) or not e.headers.get("Location"):
                raise GitHubError(f"GET {url}: {e.code}") from e
            resp = urllib.request.urlopen(urllib.request.Request(e.headers["Location"],
                                                                 headers={"User-Agent": "sgx-lab"}), timeout=timeout)
        with resp, open(dest, "wb") as f:
            while True:
                c = resp.read(1 << 20)
                if not c:
                    break
                f.write(c)

    # helpers
    def status(self, repo, sha, state, context, description, target_url=None):
        body = {"state": state, "context": context, "description": description[:140]}
        if target_url:
            body["target_url"] = target_url
        return self.req("POST", f"/repos/{repo}/statuses/{sha}", body)

    def comment(self, repo, pr, body):
        return self.req("POST", f"/repos/{repo}/issues/{pr}/comments", {"body": body})

    def edit_comment(self, repo, cid, body):
        return self.req("PATCH", f"/repos/{repo}/issues/comments/{cid}", {"body": body})

    def remove_label(self, repo, pr, label):
        from urllib.parse import quote
        try:
            self.req("DELETE", f"/repos/{repo}/issues/{pr}/labels/{quote(label)}")
        except GitHubError:
            pass

    def permission(self, repo, user):
        try:
            return self.get(f"/repos/{repo}/collaborators/{user}/permission").get("permission")
        except GitHubError:
            return "none"


def token_expiry(now=None):
    """The github-token's expiry (GitHub's header, else github_token_expires), days left, and a warning
    inside token_warn_days."""
    import calendar
    from . import db
    from .config import CFG
    v = db.gh_get("token-expires") or CFG.get("github_token_expires")
    if not v:
        return {"expires": None, "days_left": None, "warning": None}
    v = str(v)
    try:
        t = calendar.timegm(time.strptime(v[:19], "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        t = calendar.timegm(time.strptime(v[:10], "%Y-%m-%d"))
    days = (t - (now or time.time())) / 86400
    warn = None
    if days <= 0:
        warn = f"the github-token expired {v}: the lab cannot post statuses until a new one is stored"
    elif days < CFG.get("token_warn_days", 14):
        warn = (f"the github-token expires in {days:.0f} days ({v}): make a new fine-grained token with the same "
                "permissions and store it with `sgx-lab secret set github-token`")
    return {"expires": v, "days_left": round(days, 1), "warning": warn}
