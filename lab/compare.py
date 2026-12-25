"""Compare base and candidate in the suites' common shapes (lab/plugins/suites.py)."""
from . import stats

PASSLIKE = {"Pass", "Flake", "ExpectedFail", "KnownFlake"}
SKIPLIKE = {"Skip", "NotSupported", "none"}


def classify_list(runs, reruns, kits=("base", "cand")):
    """Cases that differ were rerun twice per kit: stable pass->fail is a regression, stable fail->pass a
    fix, mixed results flaky, anything else changed."""
    a, b = kits
    base, cand = runs.get(a, {}), runs.get(b, {})
    reb, rec = reruns.get(a, []), reruns.get(b, [])
    res = {"cases": len(base), "base_pass": sum(1 for v in base.values() if v in PASSLIKE),
           "cand_pass": sum(1 for v in cand.values() if v in PASSLIKE),
           "regressions": [], "fixes": [], "flaky": [], "changed": []}
    for t in sorted(set(base) | set(cand)):
        sb, sc = base.get(t, "none"), cand.get(t, "none")
        if sb == sc:
            continue
        bs = [sb] + [r.get(t) for r in reb if r.get(t)]
        cs = [sc] + [r.get(t) for r in rec if r.get(t)]
        bp, cp = all(x in PASSLIKE for x in bs), all(x in PASSLIKE for x in cs)
        bf, cf = all(x not in PASSLIKE | SKIPLIKE for x in bs), all(x not in PASSLIKE | SKIPLIKE for x in cs)
        row = {"test": t, "base": bs, "cand": cs}
        if bp and cf:
            res["regressions"].append(row)
        elif bf and cp:
            res["fixes"].append(row)
        elif len(set(bs)) > 1 or len(set(cs)) > 1:
            res["flaky"].append(row)
        else:
            res["changed"].append(row)
    return res


def cases(parsed, kits=("base", "cand")):
    return {name: classify_list(v["runs"], v["reruns"], kits) for name, v in parsed.get("lists", {}).items()}


def metrics(data, lower_better=(), min_pct=2.0, k=3.0, kits=("base", "cand")):
    a, b = kits
    return {m: stats.compare(s.get(a, []), s.get(b, []), higher_is_better=m not in lower_better,
                             min_pct=min_pct, k=k) for m, s in sorted(data.items())}
