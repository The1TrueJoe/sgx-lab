"""Reporters: where results go. The job directory and the MCP/dashboard views always have them; a reporter
publishes them. Public text comes from lab/report.py (scrubbed, cores and SoCs only)."""
import json
import os
import time
from . import Plugin, register
from .. import db, report
from ..config import CFG


class Reporter(Plugin):
    def pending(self, job_row, desc="queued on the lab"):
        pass

    def post(self, job_row, status, res, b):
        pass


def _target(job_row):
    return job_row.get("sha") and job_row.get("context")


@register("reporter", "none")
class NoReporter(Reporter):
    pass


@register("reporter", "dry-run")
class DryRun(Reporter):
    """Writes the status and comment it would post into the job dir (status.json, comment.md)."""
    def _write(self, job_row, state, desc, body):
        d = os.path.join(CFG["jobs_dir"], str(job_row["id"]))
        os.makedirs(d, exist_ok=True)
        repo = json.loads(job_row["params"] or "{}").get("repo", CFG["repo"])
        rec = {"would_post": f"/repos/{repo}/statuses/{job_row.get('sha')}", "state": state,
               "context": job_row.get("context"), "description": desc, "t": time.time()}
        with open(os.path.join(d, "status.json"), "a") as f:
            f.write(json.dumps(rec) + "\n")
        if body:
            with open(os.path.join(d, "comment.md"), "w") as f:
                f.write(f"<!-- would post to /repos/{repo}/issues/{job_row.get('pr')}/comments -->\n{body}\n")

    def pending(self, job_row, desc="queued on the lab"):
        if _target(job_row):
            self._write(job_row, "pending", report.assert_public(report.scrub(desc)), None)

    def post(self, job_row, status, res, b):
        if not _target(job_row):
            return
        state, desc, body = report.render(job_row, status, res, b)
        self._write(job_row, state, desc, body)
        db.event(f"dry-run: would post {state} to {job_row['context']}", job_id=job_row["id"])


@register("reporter", "github-status")
class GitHubStatus(Reporter):
    """Commit status per core and job type, plus a short PR comment; target_url points at the comment.
    Needs the github-token secret (fine-grained: commit statuses write, pull requests write)."""
    def pending(self, job_row, desc="queued on the lab"):
        if not _target(job_row):
            return
        from ..github import GH
        try:
            repo = json.loads(job_row["params"]).get("repo", CFG["repo"])
            GH().status(repo, job_row["sha"], "pending", job_row["context"], report.assert_public(report.scrub(desc)))
        except Exception as e:
            db.event(f"GitHub pending post failed: {e}", job_id=job_row["id"], level="warn")

    def post(self, job_row, status, res, b):
        if not _target(job_row):
            return
        from ..github import GH
        try:
            state, desc, body = report.render(job_row, status, res, b)
            repo = json.loads(job_row["params"]).get("repo", CFG["repo"])
            gh = GH()
            url = None
            if body and job_row.get("pr"):
                url = gh.comment(repo, job_row["pr"], body).get("html_url")
            gh.status(repo, job_row["sha"], state, job_row["context"], desc, target_url=url)
            db.event(f"posted {state} to {job_row['context']} on {job_row['sha'][:8]}", job_id=job_row["id"])
        except Exception as e:
            db.event(f"GitHub post failed: {e}", job_id=job_row["id"], level="error")


def reporter():
    from . import make
    return make("reporter", {"plugin": CFG.get("reporter", "dry-run")})
