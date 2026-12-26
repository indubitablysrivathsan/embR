"""Descriptive ex-post review of RV_observations.csv. Tickers and maturity roles are never pooled. No signals, no profitability claims.

Observations of one expiry have overlapping return windows: n is NOT a count of independent observations (n_expiries is shown beside it).
"""
from __future__ import annotations

import csv
import hashlib
import math
from collections import Counter, defaultdict

from ..config import Settings
from ..volatility import realised_variance as rv
from .realised_variance import load_config, output_dir
from .variance_pilot_eligibility import _q, _write
from .variance_pilot_review import PilotReviewError

NUMERIC = ["maturity_years", "implied_variance", "implied_volatility", "realised_variance_sum", "realised_variance_annualised", "realised_volatility", "variance_spread",
           "volatility_spread", "start_index_close", "expiry_index_close"]
K = ["ticker", "maturity_role"]
STATS = ["mean", "median", "p05", "p25", "p75", "p95", "min", "max"]


def read_observations(path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        for c in NUMERIC:
            r[c] = float(r[c]) if r[c] != "" else None
    return rows


def stats(v):
    if not v:
        return [None] * len(STATS)
    return [math.fsum(v) / len(v), _q(v, 0.5), _q(v, 0.05), _q(v, 0.25), _q(v, 0.75), _q(v, 0.95), min(v), max(v)]


def grouped(rows, *extra):
    g = defaultdict(list)
    for r in rows:
        g[tuple(r[k] for k in (*K, *extra))].append(r)
    return sorted(g.items())


def compare_row(g):
    iv = [r["implied_variance"] for r in g]
    real = [r["realised_variance_annualised"] for r in g]
    spread = [r["variance_spread"] for r in g]
    vol = [r["volatility_spread"] for r in g]
    pos, neg = sum(x > 0 for x in spread), sum(x < 0 for x in spread)
    s = stats(spread)
    return [len(g), len({r["normalised_expiry"] for r in g}), math.fsum(iv) / len(iv), _q(iv, 0.5), math.fsum(real) / len(real), _q(real, 0.5),
            s[0], s[1], s[2], s[3], s[4], s[5], pos, neg, 100 * pos / len(g), math.fsum(vol) / len(vol), _q(vol, 0.5)]


COMPARE = ["n", "n_expiries", "mean_implied_variance", "median_implied_variance", "mean_realised_variance", "median_realised_variance", "mean_variance_spread",
           "median_variance_spread", "p05_spread", "p25_spread", "p75_spread", "p95_spread", "positive_spread_count", "negative_spread_count", "positive_spread_pct",
           "mean_volatility_spread", "median_volatility_spread"]


def reconcile(ok_rows, tol) -> list[list]:
    checks = {"annualised_rv=sum/maturity_years": lambda r: math.isclose(r["realised_variance_annualised"], r["realised_variance_sum"] / r["maturity_years"], rel_tol=tol, abs_tol=1e-15),
              "realised_volatility^2=annualised_rv": lambda r: math.isclose(r["realised_volatility"] ** 2, r["realised_variance_annualised"], rel_tol=tol, abs_tol=1e-15),
              "variance_spread=implied-realised": lambda r: math.isclose(r["variance_spread"], r["implied_variance"] - r["realised_variance_annualised"], rel_tol=tol, abs_tol=1e-12),
              "implied_volatility^2=implied_variance": lambda r: math.isclose(r["implied_volatility"] ** 2, r["implied_variance"], rel_tol=tol, abs_tol=1e-15)}
    return [[name, len(ok_rows), sum(not f(r) for r in ok_rows)] for name, f in checks.items()]


def review(settings: Settings, run_id: str) -> dict:
    cfg = load_config(settings)
    out = output_dir(settings, run_id)
    source = out / "RV_observations.csv"
    if not source.is_file():
        raise PilotReviewError(f"{source} not found: run scripts/build_realised_variance.py first")
    rows = read_observations(source)
    ok = [r for r in rows if r["status"] == rv.OK]
    tables = {}
    tables["RV_coverage"] = (K + ["total_observations", "successful_observations", "failed_observations", "success_pct"],
                             [[*k, len(g), n := sum(r["status"] == rv.OK for r in g), len(g) - n, 100 * n / len(g)] for k, g in grouped(rows)])
    tables["RV_status_breakdown"] = (K + ["status", "rv_status", "n_distinct_failure_details", "n"],
                                     [[*k, len({r["failure_reason"] for r in g}), len(g)] for k, g in grouped(rows, "status", "rv_status")])
    tables["RV_distribution"] = (K + ["measure", "n"] + STATS,
                                 [[*k, m, len(g)] + stats([r[m] for r in g]) for k, g in grouped(ok) for m in ("realised_variance_annualised", "realised_volatility")])
    tables["RV_implied_vs_realised"] = (K + COMPARE, [[*k, *compare_row(g)] for k, g in grouped(ok)])
    breakdown = []
    for dim in ("dte_group", "year", "period", "regime"):
        breakdown += [[*k[:2], dim, k[2], *compare_row(g)] for k, g in grouped(ok, dim)]
    tables["RV_breakdowns"] = (K + ["dimension", "value"] + COMPARE, breakdown)
    cols = K + ["trade_date", "normalised_expiry", "implied_variance", "realised_variance_annualised", "variance_spread", "start_index_close", "expiry_index_close",
                "n_observed_returns", "dte_calendar_days", "status", "warnings"]
    extremes = []
    for k, g in grouped(ok):
        ordered = sorted(g, key=lambda r: (r["variance_spread"], r["trade_date"], r["normalised_expiry"]))
        n = int(cfg["extreme_n"])
        for label, pick in (("most_negative", [r for r in ordered[:n] if r["variance_spread"] < 0]),
                            ("most_positive", [r for r in ordered[::-1][:n] if r["variance_spread"] > 0])):
            extremes += [[label, i] + [r[c] for c in cols] for i, r in enumerate(pick, 1)]
    tables["RV_extremes"] = (["side", "rank"] + cols, extremes)
    # realised variance of eligible vs excluded chains: did the eligibility rule remove unusually turbulent horizons?
    selection = []
    for k, g in grouped([r for r in rows if r["rv_status"] == rv.OK and r["status"] != rv.NONPOSITIVE_MATURITY], "period", "implied_eligible"):
        selection.append([*k, len(g)] + stats([r["realised_variance_annualised"] for r in g]))
    tables["RV_selection"] = (K + ["period", "implied_eligible", "n"] + STATS, selection)
    checks = reconcile(ok, float(cfg["reconcile_rel_tol"]))
    tables["RV_reconciliation"] = (["check_name", "n_checked", "n_violations"], checks)
    for name, (head, data) in tables.items():
        _write(out / f"{name}.csv", head, data)
    names = sorted([f"{n}.csv" for n in tables] + ["RV_observations.csv"])
    _write(out / "RV_fingerprint.csv", ["file", "md5"], [[n, hashlib.md5((out / n).read_bytes()).hexdigest()] for n in names])
    if any(c[2] for c in checks):
        raise PilotReviewError(f"reconciliation violations, see {out / 'RV_reconciliation.csv'}")
    return {"out_dir": str(out), "observations": len(rows), "successful": len(ok), **{f"status {k}": v for k, v in sorted(Counter(r["status"] for r in rows).items())}}
