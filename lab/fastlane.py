"""The performance fast lane: a status `lab/fast-lane` on a PR head when everything the lab can check says the
change may merge without a review. The merge itself is the repository's automerge workflow, which reads this
status; the lab never merges.

Success needs, for the head commit: the lab gate finished with 0 pass->fail and nothing unrun; the lab perf run
finished `faster` or `neutral`; CI and lint green; no protected path touched. The description starts `no review
needed` when the author is a maintainer or in the base branch's .github/trusted.yml, else `checks passed, needs
one maintainer approval`. Anything missing is a pending status with the reasons. lab.yaml:
fastlane: {context, protected [globs], trusted_file}."""
import base64
import fnmatch
import json
import time
import yaml
from . import db
from .config import CFG

PROTECTED = [".github/", "tools/ci/", "tools/lint/", "docs/uapi/", "drm/powervr_sgx/include/uapi/", "ukernel/golden/",
             "mesa/src/gallium/drivers/sgx/ci/", "**/*-fails.txt", "**/*-flakes.txt", "**/*-skips.txt",
             "**/*-xfail.txt", "**/*expected*", "**/*golden*"]   # the same list as FAST_PROTECTED in the repo's tools/ci/automerge.py


def conf():
    return CFG.get("fastlane") or {}


def context():
    return conf().get("context", "lab/fast-lane")


def is_protected(path, pats=None):
    for p in pats or conf().get("protected") or PROTECTED:
        if p.endswith("/") and path.startswith(p):
            return True
        if fnmatch.fnmatchcase(path, p) or (p.startswith("**/") and fnmatch.fnmatchcase(path, p[3:])):
            return True
    return False


def trusted_users(gh, repo, ref):
    """Logins in .github/trusted.yml (users: [...]) on the BASE branch, cached ten minutes; never the PR's copy."""
    key = f"trusted:{ref}"
    c = db.gh_get(key)
    if c and time.time() - c["t"] < 600:
        return c["users"]
    users = []
    try:
        d = gh.get(f"/repos/{repo}/contents/{conf().get('trusted_file', '.github/trusted.yml')}?ref={ref}")
        doc = yaml.safe_load(base64.b64decode(d["content"])) or {}
        users = [str(u) for u in (doc.get("users") if isinstance(doc, dict) else doc) or []]
    except Exception:
        pass
    db.gh_set(key, {"t": time.time(), "users": users})
    return users


def is_trusted(gh, repo, pr):
    a = pr["user"]["login"]
    return a in CFG.get("maintainers", []) or a in trusted_users(gh, repo, pr["base"]["ref"]) or \
        gh.permission(repo, a) in ("admin", "maintain", "write") and pr["head"]["repo"] and pr["head"]["repo"]["full_name"] == repo


def files(gh, repo, n):
    out, page = [], 1
    while page <= 10:
        r = gh.get(f"/repos/{repo}/pulls/{n}/files?per_page=100&page={page}")
        out += [f["filename"] for f in r] + [f["previous_filename"] for f in r if f.get("previous_filename")]
        if len(r) < 100:
            break
        page += 1
    return out


def ci_green(gh, repo, sha):
    """Every check run finished well and no non-lab commit status is failing or pending."""
    runs = gh.get(f"/repos/{repo}/commits/{sha}/check-runs?per_page=100").get("check_runs", [])
    if not runs:
        return False, "no CI checks yet"
    bad = [r["name"] for r in runs if r["status"] != "completed" or r["conclusion"] not in ("success", "skipped", "neutral")]
    st = gh.get(f"/repos/{repo}/commits/{sha}/status")
    bad += [s["context"] for s in st.get("statuses", []) if not s["context"].startswith("lab/") and s["state"] != "success"]
    return (not bad), (f"CI not green: {', '.join(sorted(set(bad))[:3])}" if bad else "")


def lab_result(pr_n, sha, typ):
    """The newest lab job of this type for this exact head: its result, {"unfinished": status}, or None."""
    for r in db.q("SELECT status, result, sha, params FROM jobs WHERE pr=? AND type=? ORDER BY id DESC", pr_n, typ):
        head = str(r["sha"] or json.loads(r["params"] or "{}").get("cand_sha", ""))
        if head[:8] == sha[:8]:
            return json.loads(r["result"] or "{}") if r["status"] == "done" else {"unfinished": r["status"]}
    return None


def decide(gh, repo, pr):
    """(state, description) for the PR's head."""
    n, sha = pr["number"], pr["head"]["sha"]
    why = []
    g, b = lab_result(n, sha, "gate"), lab_result(n, sha, "bench")
    if not g or "unfinished" in g:
        why.append("lab gate not finished")
    else:
        regs = sum(len(v.get("regressions", [])) for v in (g.get("lists") or {}).values())
        if g.get("verdict") != "success" or regs or g.get("not_run"):
            why.append(f"lab gate: {regs} pass->fail" if regs else "lab gate did not pass")
    if not b or "unfinished" in b:
        why.append("lab perf not finished")
    elif b.get("verdict") != "success" or b.get("perf") not in ("faster", "neutral"):
        why.append(f"lab perf: {b.get('perf') or 'no result'}")
    prot = sorted({f for f in files(gh, repo, n) if is_protected(f)})
    if prot:
        why.append(f"protected path: {prot[0]}" + (f" (+{len(prot) - 1})" if len(prot) > 1 else ""))
    ok, msg = ci_green(gh, repo, sha)
    if not ok:
        why.append(msg)
    if why:
        return "pending", "; ".join(why)[:140]
    perf = b.get("perf")
    if is_trusted(gh, repo, pr):
        return "success", f"no review needed: gate 0 pass->fail, perf {perf}"
    return "success", f"checks passed, needs one maintainer approval: perf {perf}"


def run(gh):
    """Each poll: PRs of a live core that have a finished lab gate or bench for their head get the status."""
    repo = CFG["repo"]
    if not CFG.get("live_cores") or CFG.get("reporter") != "github-status":
        return
    rows = db.q("SELECT DISTINCT pr FROM jobs WHERE pr IS NOT NULL AND status='done' AND type IN ('gate','bench') "
                "AND created > ?", time.time() - 14 * 86400)
    if not rows:
        return
    open_prs = {p["number"]: p for p in gh.get(f"/repos/{repo}/pulls?state=open&per_page=100")}
    for r in rows:
        pr = open_prs.get(r["pr"])
        if not pr:
            continue
        state, desc = decide(gh, repo, pr)
        key = f"fastlane:{pr['number']}:{pr['head']['sha']}"
        if (db.gh_get(key) or {}).get("d") == [state, desc]:
            continue
        gh.status(repo, pr["head"]["sha"], state, context(), desc)
        db.gh_set(key, {"d": [state, desc]})
        db.event(f"fast lane #{pr['number']} {pr['head']['sha'][:8]}: {state}: {desc}")
