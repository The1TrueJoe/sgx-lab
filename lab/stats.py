"""Noise-aware comparison of interleaved benchmark rounds."""
import statistics


def median(xs):
    return statistics.median(xs) if xs else None


def iqr(xs):
    if len(xs) < 2:
        return 0.0
    s = sorted(xs)
    q = statistics.quantiles(s, n=4, method="inclusive")
    return q[2] - q[0]


def mad(xs):
    m = median(xs)
    return median([abs(x - m) for x in xs]) if xs else 0.0


def compare(base, cand, higher_is_better=True, min_pct=2.0, k=3.0, floor_noise_pct=0.0):
    """Verdict for one metric. Noise = 1.4826*MAD per side, relative to the base median.
    Regression only when the change is worse than max(min_pct, k * noise%)."""
    mb, mc = median(base), median(cand)
    if not base or not cand or not mb:
        return {"verdict": "no-data", "base": mb, "cand": mc}
    delta = (mc - mb) / abs(mb) * 100.0
    if not higher_is_better:
        delta = -delta
    noise = max(1.4826 * mad(base), 1.4826 * mad(cand)) / abs(mb) * 100.0
    noise = max(noise, floor_noise_pct)
    thr = max(min_pct, k * noise)
    if delta < -thr:
        v = "regression"
    elif delta > thr:
        v = "improvement"
    else:
        v = "same"
    return {"verdict": v, "base": mb, "cand": mc, "delta_pct": round(delta, 2), "noise_pct": round(noise, 2),
            "threshold_pct": round(thr, 2), "n_base": len(base), "n_cand": len(cand),
            "spread_base": round(iqr(base), 3), "spread_cand": round(iqr(cand), 3),
            "range_base": [min(base), max(base)], "range_cand": [min(cand), max(cand)],
            "values_base": base, "values_cand": cand}
