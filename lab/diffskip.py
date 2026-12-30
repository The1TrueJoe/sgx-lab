"""Skip a gate the repository's own output diff already answers.

A change that only reshuffles driver or compiler code, with a drm-shim diff run that found the core's output
byte-identical, can't change what the core's gate would measure. When every file of a PR is on the covered list
and that diff job finished green with no differing output for the core, the lab posts a success status
("skipped: SGX545 output identical", linking the diff job) instead of queueing a gate that takes hours.

Never skipped when: the diff job is missing, running or failed; its result is missing or unreadable; the PR is
not a branch in the repository (a fork's diff runs the fork's own harness); any file is not covered (kernel,
microkernel, winsys, the diff harness and its workflow, expectation lists, anything unlisted); the PR lists no
files. lab.yaml:

  diff_skip:
    sgx545:
      workflow: .github/workflows/driver-diff.yml      # the diff's workflow file
      artifact: diff-result                            # holds result.json {"differ": ["sgx545-...", ...]}
      paths: ["mesa/src/sgx/**", "mesa/src/gallium/drivers/sgx/**", "**/*.md"]     # files the diff covers
      paths_not: ["mesa/src/gallium/drivers/sgx/ci/**"]                             # ... except these

An absent `diff_skip` (or core) changes nothing."""
import fnmatch
import io
import json
import re
import zipfile
from . import report
from .config import CFG


def conf(core):
    c = (CFG.get("diff_skip") or {}).get(core)
    return c if c and c.get("workflow") and c.get("artifact") and c.get("paths") else None


def matches(path, pats):
    for p in pats or []:
        if p.endswith("/") and path.startswith(p):
            return True
        if fnmatch.fnmatchcase(path, p) or (p.startswith("**/") and fnmatch.fnmatchcase(path, p[3:])):
            return True
    return False


def covered(paths, c):
    return bool(paths) and all(matches(f, c["paths"]) and not matches(f, c.get("paths_not")) for f in paths)


def differ(result, core):
    """The core's differing entries of a diff's result.json, or None when it isn't exactly {"differ": [str...]}."""
    if not isinstance(result, dict) or not isinstance(result.get("differ"), list):
        return None
    if not all(isinstance(x, str) for x in result["differ"]):
        return None
    return [x for x in result["differ"] if re.fullmatch(re.escape(core) + r"(-[A-Za-z0-9_.-]*)?", x)]


def diff_run(gh, repo, sha, workflow):
    """The newest pull_request run of the diff workflow on this head, or None."""
    runs = gh.get(f"/repos/{repo}/actions/runs?head_sha={sha}&per_page=100").get("workflow_runs", [])
    mine = [r for r in runs if r.get("path") == workflow and r.get("event") == "pull_request"
            and r.get("head_sha") == sha]
    return max(mine, key=lambda r: (r["run_number"], r.get("run_attempt", 1)), default=None)


def result_of(gh, repo, run, artifact, tmp):
    """result.json from the run's artifact, or None."""
    arts = gh.get(f"/repos/{repo}/actions/runs/{run['id']}/artifacts?per_page=100").get("artifacts", [])
    a = next((x for x in arts if x["name"] == artifact and not x.get("expired")), None)
    if not a:
        return None
    zp = f"{tmp}/{run['id']}.zip"
    gh.download(a["archive_download_url"], zp)
    with zipfile.ZipFile(zp) as z:
        if "result.json" not in z.namelist() or z.getinfo("result.json").file_size > (1 << 20):
            return None
        return json.load(io.TextIOWrapper(z.open("result.json"), encoding="utf-8"))


def decide(gh, repo, pr, core, files, now=None):
    """("skip", description, diff run URL) when the gate may be skipped; ("wait", why, None) while the diff
    job is still running (at most wait_min after it started: it has its own timeout); else ("run", why, None)."""
    import calendar
    import tempfile
    import time
    c = conf(core)
    if not c:
        return "run", "no diff skip configured", None
    if not (pr["head"]["repo"] and pr["head"]["repo"]["full_name"] == repo):
        return "run", "not a branch in the repository", None
    if not covered(files, c):
        return "run", "a changed file is not covered by the diff", None
    run = diff_run(gh, repo, pr["head"]["sha"], c["workflow"])
    if not run:
        return "run", "no diff run on this head", None
    if run.get("status") != "completed":
        t0 = calendar.timegm(time.strptime((run.get("run_started_at") or run["created_at"])[:19], "%Y-%m-%dT%H:%M:%S"))
        if (now or time.time()) - t0 < 60 * c.get("wait_min", 130):
            return "wait", "the diff job is still running", None
        return "run", "the diff job ran too long", None
    if run.get("conclusion") != "success":
        return "run", f"diff run {run.get('conclusion')}", None
    with tempfile.TemporaryDirectory() as tmp:
        res = result_of(gh, repo, run, c["artifact"], tmp)
    d = differ(res, core)
    if d is None:
        return "run", "diff result missing or unreadable", None
    if d:
        return "run", f"{core} output differs", None
    return "skip", f"skipped: {core.upper()} output identical", run["html_url"]


def post(gh, repo, pr, typ, core, why, url):
    """The success status the gate would have ended with; the text goes through the same scrub as any post."""
    gh.status(repo, pr["head"]["sha"], "success", report.context(typ, core), report.assert_public(report.scrub(why)),
              target_url=url)
