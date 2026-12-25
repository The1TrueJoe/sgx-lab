"""Minimal GitHub REST client (urllib). Token from the age store: github-token."""
import json
import time
import urllib.error
import urllib.request
from . import secrets

API = "https://api.github.com"


class GitHubError(Exception):
    pass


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

    def get(self, path):
        return self.req("GET", path)

    def download(self, url, dest, timeout=600):
        """Artifact zip download (follows the redirect to blob storage)."""
        r = urllib.request.Request(url)
        r.add_header("Authorization", f"Bearer {self.token}")
        r.add_header("Accept", "application/vnd.github+json")
        r.add_header("User-Agent", "sgx-lab")
        with urllib.request.urlopen(r, timeout=timeout) as resp, open(dest, "wb") as f:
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
