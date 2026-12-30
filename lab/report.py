"""Public text for results: commit status descriptions and the short PR comment. It names the core and the
SoC only. Everything goes through scrub() and assert_public(): the site's private words, every board's
local name, hostnames, MAC and private IP addresses never reach public text."""
import re
from . import inventory
from .config import CFG

ADDR = r"\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b|\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[\w-]+\.local\b"
_cache = {}


def forbidden():
    words = set(CFG.get("private_words") or [])
    for b in inventory.boxes().values():
        words.add(b["name"])
        for k in ("discovery", "transport"):
            a = (b.get(k) or {}).get("address") or (b.get(k) or {}).get("host")
            if a:
                words.add(a)
        if b.get("legacy_lock"):
            words.add(b["legacy_lock"])
    words = sorted((w for w in words if w), key=len, reverse=True)
    key = tuple(words)
    if key not in _cache:
        alt = "|".join(re.escape(w) for w in words)
        _cache.clear()
        _cache[key] = re.compile((rf"(?<![\w-])(?:{alt})(?![\w-])|" if alt else "") + ADDR, re.I)
    return _cache[key]


def scrub(text):
    return forbidden().sub("[redacted]", text)


def assert_public(text):
    m = forbidden().search(text)
    if m:
        raise ValueError("public text would contain a private word or address")
    return text


CONTEXT = {"gate": "gate", "bench": "perf", "smoke": "smoke", "custom": "custom"}


def context(job_type, core):
    return f"lab/{core}-{CONTEXT.get(job_type, job_type)}"


def _pct(v):
    return f"{v:+.1f}%" if isinstance(v, (int, float)) else "n/a"


def _num(v):
    return f"{v:.6g}" if isinstance(v, float) else str(v)


def _sha(res, side):
    return (res.get("builds", {}).get(side, {}).get("sha") or "?")[:8]


def gate_md(b, res):
    lines = [f"**Lab gate** ({inventory.public_board(b)}), base `{_sha(res, 'base')}` vs candidate "
             f"`{_sha(res, 'cand')}`, same boot:", "",
             "| List | Cases | Pass base → cand | Pass→fail | Fail→pass | Flaky |", "|---|---|---|---|---|---|"]
    lists = res.get("lists", {})
    for m, v in lists.items():
        if m in res.get("not_run", []):
            lines.append(f"| {m} | {v['cases'] or 'did not run'} | no case passed on either kit | | | |")
            continue
        lines.append(f"| {m} | {v['cases']} | {'(base on failures only)' if v.get('base_subset') else v['base_pass']} → {v['cand_pass']} | "
                     f"{len(v['regressions'])} | {len(v['fixes'])} | {len(v['flaky'])} |")
    for m, v in lists.items():
        if v["regressions"]:
            lines += ["", f"Pass→fail in {m} (stable over 3 runs):"]
            lines += [f"- `{r['test']}`: {r['base'][0]} → {r['cand'][0]}" for r in v["regressions"][:25]]
            if len(v["regressions"]) > 25:
                lines.append(f"- … and {len(v['regressions']) - 25} more")
        if v["fixes"]:
            names = ", ".join(f"`{r['test']}`" for r in v["fixes"][:8])
            lines += ["", f"Fail→pass in {m}: {len(v['fixes'])}" + (f": {names}" if len(v["fixes"]) <= 8 else "")]
    for kit, fl in (res.get("faults") or {}).items():
        if fl:
            lines += ["", f"GPU faults on the {'candidate' if kit == 'cand' else 'base'} kit, each test run alone "
                      f"({len(fl)} tests, {sum(fl.values())} fault lines):"]
            lines += [f"- `{t}`: {n}" for t, n in list(fl.items())[:15]]
    if res.get("stop"):
        lines += ["", "The run stopped on a kernel oops; the board is held for a look."]
    return "\n".join(lines)


def bench_md(b, res):
    lines = [f"**Lab perf** ({inventory.public_board(b)}), base `{_sha(res, 'base')}` vs candidate "
             f"`{_sha(res, 'cand')}`, interleaved rounds:", "",
             "| Metric | Base | Candidate | Change | Band | Verdict |", "|---|---|---|---|---|---|"]
    for m, v in res.get("metrics", {}).items():
        lines.append(f"| {m} | {_num(v.get('base'))} | {_num(v.get('cand'))} | {_pct(v.get('delta_pct'))} | "
                     f"±{v.get('threshold_pct', 0)}% (n={v.get('n_base', 0)}/{v.get('n_cand', 0)}) | {v['verdict']} |")
    src = "this board's own run-to-run spread over the dev history" if res.get("bands") == "history" else "this run's own spread"
    lines += ["", f"**Perf verdict: {res.get('perf', 'n/a')}.** Medians; a change counts only beyond its band "
              f"(3× {src}, at least {'1' if res.get('bands') == 'history' else '2'}%). Higher is better except `-ms` and `-us`."]
    q = res.get("quiet") or {}
    if q.get("mode", "off") != "off":
        parts = ([f"{len(q.get('stopped', []))} board services stopped"] if q.get("stopped") is not None and q["mode"] != "chrt" else []) + \
                ([f"SCHED_FIFO {q['chrt']}" + ("" if q.get("chrt_applied", True) else " (refused)")] if q.get("chrt") else [])
        lines.append(f"Quiet board: {', '.join(parts)}.")
    else:
        lines.append("Quiet board: off (board services ran during the bench).")
    return "\n".join(lines)


def smoke_md(b, res):
    return f"**Lab smoke** ({inventory.public_board(b)}): {res.get('verdict')}"


MD = {"gate": gate_md, "bench": bench_md, "smoke": smoke_md}


def description(job_type, res, status):
    if status != "done":
        return f"lab {status}"
    if job_type == "gate":
        lists = res.get("lists", {}).values()
        if res.get("verdict") == "error":
            nr = res.get("not_run") or []
            return f"no results: {', '.join(nr)}"[:140] if nr else "gate run error"
        r, f = sum(len(v["regressions"]) for v in lists), sum(len(v["fixes"]) for v in lists)
        return f"{sum(v['cases'] for v in lists)} cases: {r} pass→fail, {f} fail→pass"
    if job_type == "bench":
        reg, better = res.get("regressions", []), res.get("improvements", [])
        if reg:
            return f"slower: {', '.join(reg)}"[:140]
        if better:
            return f"faster: {', '.join(better)}"[:140]
        return f"neutral: {len(res.get('metrics', {}))} metrics within noise"
    return res.get("verdict", status)


STATE = {"success": "success", "failure": "failure", "error": "error"}


def render(job_row, status, res, b):
    """(state, description, comment or None), all public-safe."""
    state = STATE.get(res.get("verdict"), "error") if status == "done" else "error"
    desc = assert_public(scrub(description(job_row["type"], res, status)))
    md = MD.get(job_row["type"])
    body = assert_public(scrub(md(b, res))) if md and b and status == "done" else None
    return state, desc, body
