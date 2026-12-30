"""Compare base and candidate in the suites' common shapes (lab/plugins/suites.py)."""
from . import stats

PASSLIKE = {"Pass", "Flake", "ExpectedFail", "KnownFlake"}
SKIPLIKE = {"Skip", "NotSupported", "none"}


def classify_list(runs, reruns, kits=("base", "cand"), base_subset=False):
    """Cases that differ were rerun twice per kit: stable pass->fail is a regression, stable fail->pass a
    fix, mixed results flaky, anything else changed."""
    a, b = kits
    base, cand = runs.get(a, {}), runs.get(b, {})
    reb, rec = reruns.get(a, []), reruns.get(b, [])
    res = {"cases": len(cand) if base_subset else len(base), "base_pass": sum(1 for v in base.values() if v in PASSLIKE),
           "base_subset": base_subset,
           "cand_pass": sum(1 for v in cand.values() if v in PASSLIKE),
           "regressions": [], "fixes": [], "flaky": [], "changed": []}
    # base_subset: the base ran only where the candidate did not pass, the rest cannot have regressed
    for t in sorted(set(base) | ({t for t, v in cand.items() if v != "Pass"} if base_subset else set(cand))):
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
    return {name: classify_list(v["runs"], v["reruns"], kits, v.get("base_subset", False)) for name, v in parsed.get("lists", {}).items()}


def metrics(data, lower_better=(), min_pct=2.0, k=3.0, kits=("base", "cand"), floors=None, floor_min_pct=1.0):
    """Per metric verdicts. floors {metric: noise %} come from the lab's history of the board; a metric with one
    is judged against max(floor_min_pct, k x its noise), the others against max(min_pct, k x the job's own noise)."""
    a, b = kits
    floors = floors or {}
    return {m: stats.compare(s.get(a, []), s.get(b, []), higher_is_better=m not in lower_better,
                             min_pct=floor_min_pct if m in floors else min_pct, k=k, floor_noise_pct=floors.get(m, 0.0))
            for m, s in sorted(data.items())}


def perf_verdict(metrics_):
    """faster: one metric better beyond its band and none worse; slower: any worse beyond its band; else neutral."""
    vs = [v["verdict"] for v in metrics_.values()]
    if "regression" in vs:
        return "slower"
    return "faster" if "improvement" in vs else "neutral"
