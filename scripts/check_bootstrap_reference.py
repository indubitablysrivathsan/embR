"""Independent recomputation of the block bootstrap and HAC intervals from VSR02, compared with VSR09/VSR10/VSR11 (read-only).

Deliberately does NOT import embr.stats. Shares only the documented random stream: default_rng([seed, crc32(label), length]).
Also lists every positive-maturity row without a complete realised horizon. Scope: series-level (ALL) rows only.

    python scripts/check_bootstrap_reference.py <pilot_run_id>
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
import zlib
from collections import Counter

import numpy as np

TOL = 1e-10


def month_list(first: str, last: str) -> list[str]:
    a, b = (int(d[:4]) * 12 + int(d[5:7]) - 1 for d in (first, last))
    return [f"{m // 12:04d}-{m % 12 + 1:02d}" for m in range(a, b + 1)]


def build_units(rows, kind: str, all_expiries=()) -> list[list[dict]]:
    """One list of rows per calendar month (or expiry cycle) from first to last, empty ones included."""
    if kind == "calendar_units":
        keys = month_list(min(r["trade_date"] for r in rows), max(r["trade_date"] for r in rows))
        of = lambda r: r["trade_date"][:7]
    else:
        lo, hi = min(r["normalised_expiry"] for r in rows), max(r["normalised_expiry"] for r in rows)
        keys = sorted(e for e in set(all_expiries) if lo <= e <= hi)
        of = lambda r: r["normalised_expiry"]
    return [[r for r in rows if of(r) == k] for k in keys]


def bootstrap(units, label: str, length: int, replications: int, confidence: float, seed: int) -> dict:
    n = len(units)
    per_expiry = Counter(r["normalised_expiry"] for u in units for r in u)
    values = [np.array([float(r["variance_spread"]) for r in u]) for u in units]
    weights = [np.array([1.0 / per_expiry[r["normalised_expiry"]] for r in u]) for u in units]
    rng = np.random.default_rng([seed, zlib.crc32(label.encode()), length])
    starts = rng.integers(0, n - length + 1, size=(replications, math.ceil(n / length)))
    reps = {"mean": [], "median": [], "positive_pct": [], "equal_expiry_mean": []}
    for row in starts.tolist():
        drawn = []
        for s in row:
            for u in range(s, s + length):
                if len(drawn) < n:
                    drawn.append(u)
        v = np.concatenate([values[u] for u in drawn])
        if not v.size:
            continue
        w = np.concatenate([weights[u] for u in drawn])
        reps["mean"].append(v.sum() / v.size)
        reps["median"].append(np.median(v))
        reps["positive_pct"].append(100.0 * (v > 0).sum() / v.size)
        reps["equal_expiry_mean"].append((v * w).sum() / w.sum())
    alpha = (1.0 - confidence) / 2.0
    return {k: (float(np.quantile(x, alpha)), float(np.quantile(x, 1 - alpha))) for k, x in reps.items()}


def hac_se(x, lag: int) -> float:
    n, mean = len(x), sum(x) / len(x)
    u = [v - mean for v in x]
    total = sum(a * a for a in u)
    for k in range(1, lag + 1):
        total += 2 * (1 - k / (lag + 1)) * sum(u[i] * u[i - k] for i in range(k, n))
    return math.sqrt(max(total, 0.0) / n / n)


def read(path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def compare(folder, cfg) -> list[tuple]:
    """[(table, series, block_length_or_rule, statistic, stored_lo, stored_hi, ref_lo, ref_hi, ok)]"""
    sample = read(folder / "VSR02_observation_sample.csv")
    calendar = read(folder / "VSR00_expiry_calendar.csv")
    b = cfg["bootstrap"]
    out, cache = [], {}
    for table, kind in (("VSR09_calendar_block_bootstrap", "calendar_units"), ("VSR10_expiry_block_bootstrap", "expiry_units")):
        for r in read(folder / f"{table}.csv"):
            if r["scope"] != "ALL" or r["status"] != "ok":
                continue
            key = (r["series"], kind, int(r["block_length"]))
            if key not in cache:
                mine = [s for s in sample if f"{s['ticker']}/{s['maturity_role']}" == r["series"]]
                rows = sorted((s for s in mine if s["status"] == "OK"), key=lambda s: (s["trade_date"], s["normalised_expiry"]))
                units = build_units(rows, kind, [c["expiry"] for c in calendar if c["ticker"] == r["series"].split("/")[0]])
                cache[key] = bootstrap(units, f"{r['series']}|ALL|{kind}", key[2], int(b["replications"]), float(b["confidence_level"]), int(b["seed"]))
            lo, hi = cache[key][r["statistic"]]
            a, c = float(r["lower"]), float(r["upper"])
            out.append((table, r["series"], key[2], r["statistic"], a, c, lo, hi, abs(a - lo) <= TOL and abs(c - hi) <= TOL))
    for r in read(folder / "VSR11_hac_inference.csv"):
        if r["status"] != "ok":
            continue
        rows = sorted((s for s in sample if s["ticker"] == r["ticker"] and s["maturity_role"] == r["maturity_role"] and s["status"] == "OK"), key=lambda s: s["trade_date"])
        x = [float(s["variance_spread"]) for s in rows]
        mean, se = sum(x) / len(x), hac_se(x, int(r["lag"]))
        lo, hi = mean - 1.959963984540054 * se, mean + 1.959963984540054 * se
        a, c = float(r["lower_95"]), float(r["upper_95"])
        out.append(("VSR11_hac_inference", f"{r['ticker']}/{r['maturity_role']}", r["lag_rule"], "mean", a, c, lo, hi, abs(a - lo) <= TOL and abs(c - hi) <= TOL))
    return out


def main() -> int:
    from embr.config import load_settings
    from embr.research.variance_spread import load_config, spread_dir

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id")
    args = ap.parse_args()
    s = load_settings()
    folder = spread_dir(s, args.run_id)
    results = compare(folder, load_config(s))
    for t, series, spec, stat, a, c, lo, hi, ok in results:
        if stat == "mean" or not ok:
            print(f"{t[:5]} {series:<18} {str(spec):<22} {stat:<10} stored=({a:.10g}, {c:.10g}) reference=({lo:.10g}, {hi:.10g}) {'OK' if ok else 'MISMATCH'}")
    bad = sum(not r[-1] for r in results)
    print(f"\nintervals compared={len(results)} mismatches={bad}")
    missing = Counter((r["ticker"], r["maturity_role"], r["rv_status"], r["normalised_expiry"], r["realised_variance_annualised"] != "")
                      for r in read(folder / "VSR02_observation_sample.csv") if r["rv_status"] not in ("OK", "NONPOSITIVE_MATURITY"))
    print("\nrows without a complete horizon (ticker, maturity, rv_status, expiry, has_partial_rv): n")
    for k, n in sorted(missing.items()):
        print(f"  {k}: {n}")
    partial = sum(n for k, n in missing.items() if k[-1])
    print(f"incomplete rows carrying a realised variance: {partial}")
    return 1 if bad or partial or not results else 0


if __name__ == "__main__":
    sys.exit(main())
