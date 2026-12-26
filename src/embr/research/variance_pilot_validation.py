"""Read-only economic validation of the pilot estimator. Nothing is selected or frozen, and nothing here replicates India VIX.

1. matched: thresholds 1 and 10 on exactly the chains that succeed under both.
2. gap experiment: take a well-populated threshold-1 chain (the reference), delete INTERIOR strikes following the strike pattern of a sparser
   chain of the same ticker, role and DTE group (its wing ends are kept, so truncation is not mixed in), and re-estimate. The difference is the
   effect of omitted strikes alone on real quotes. It does not measure bad quotes, and dense chains may differ from sparse ones.
3. India VIX (NIFTY only): the single expiry per date closest to 30 calendar days (23 to 37), no interpolation. Levels differ by construction;
   co-movement and differences between chains that pass and fail a filter are the diagnostics.
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from ..config import Settings
from ..volatility.variance_strip import estimate_strip
from .variance_pilot_eligibility import POLICY, _q, _write, build_population, load_config, passes
from .variance_pilot_review import check_run_matches_tables
from .variance_pilot_stress import PERIODS, gap_split, regimes, trailing_vol

REFERENCE_MAX_EXCLUDED = 0.05
DONORS_PER_REFERENCE = 3
VIX_TARGET, VIX_LOW, VIX_HIGH = 30, 23, 37
CHAIN_KEY = ("ticker", "maturity_role", "trade_date", "normalised_expiry")


def interior_mask(reference: list[dict], donor: list[dict]) -> list[dict]:
    """Reference strikes kept when imposing the donor's pattern: K0, both wing ends, and the nearest same-side strike to each donor moneyness."""
    keep = set()
    for side in ("put", "call"):
        idx = [i for i, x in enumerate(reference) if x["side"] == side]
        if not idx:
            continue
        keep.add(idx[0] if side == "put" else idx[-1])          # outermost strike only (strikes are in ascending order)
        for d in donor:
            if d["side"] == side:
                keep.add(min(idx, key=lambda i: (abs(reference[i]["moneyness"] - d["moneyness"]), i)))
    keep |= {i for i, x in enumerate(reference) if x["side"] == "k0"}
    return [reference[i] for i in sorted(keep)]


def reestimate(strikes: list[dict], forward: float, rate: float, T: float):
    k = [x["strike"] for x in strikes]
    put = [x["premium"] if x["side"] in ("put", "k0") else math.nan for x in strikes]
    call = [x["premium"] if x["side"] in ("call", "k0") else math.nan for x in strikes]
    return estimate_strip(k, put, call, forward, rate, T)


def gap_experiment(records, tables, listed, normal, maturity, rate) -> list[dict]:
    pools = defaultdict(list)
    for r in records:
        pools[(r["ticker"], r["maturity_role"], r["dte_group"])].append(r)
    out = []
    for group, rows in sorted(pools.items()):
        rows = sorted(rows, key=lambda r: (r["trade_date"], r["normalised_expiry"], r["volume_threshold"]))
        refs = [r for r in rows if r["volume_threshold"] == 1 and r["excluded_gap_share"] <= REFERENCE_MAX_EXCLUDED]
        donors = [r for r in rows if r["excluded_gap_share"] > 0.10]
        if not donors:
            continue
        for i, ref in enumerate(refs):
            key = tuple(ref[c] for c in CHAIN_KEY)
            k3 = (ref["ticker"], ref["trade_date"], ref["normalised_expiry"])
            full = tables[(*key, 1.0)]
            for j in range(DONORS_PER_REFERENCE):
                donor = donors[(i * 7919 + j * 104729) % len(donors)]          # deterministic spread over dates and thresholds
                kept = interior_mask(full, tables[(*(donor[c] for c in CHAIN_KEY), donor["volume_threshold"])])
                res = reestimate(kept, ref["forward"], rate, maturity[(*k3, 1.0)])
                if not res.ok:
                    continue
                sub = [dict(strike=float(k), delta_k=float(d), contribution=float(c)) for k, d, c in zip(res.strikes, res.delta_k, res.contribution)]
                share = gap_split(sub, listed[k3], normal[(*k3, 1.0)])[1]
                out.append(dict(ticker=group[0], maturity_role=group[1], dte_group=group[2], trade_date=ref["trade_date"], normalised_expiry=ref["normalised_expiry"],
                                achieved_excluded_share=share, iv_full=100 * ref["iv"], iv_sparse=100 * res.implied_vol, iv_diff=100 * (res.implied_vol - ref["iv"])))
    return out


def bucket(share: float) -> str:
    return "a_0_to_10pct" if share <= 0.10 else "b_10_to_25pct" if share <= 0.25 else "c_25_to_50pct" if share <= 0.50 else "d_over_50pct"


def _labels(regime, session, ticker, date):
    return ["ALL", regime.get((ticker, session[date]), "unknown")] + [n for n, (a, b) in PERIODS.items() if a <= date <= b]


def _corr(x, y) -> float:
    return float(np.corrcoef(x, y)[0, 1]) if len(x) >= 3 and np.std(x) > 0 and np.std(y) > 0 else math.nan


def vix_comparison(records, vix: dict, dte_days: dict, regime, session, loose: dict):
    """One NIFTY chain per date and threshold: calendar DTE closest to 30 within the window."""
    pick = {}
    for r in records:
        d = dte_days[(r["ticker"], r["trade_date"], r["normalised_expiry"])]
        if r["ticker"] != "NIFTY" or r["volume_threshold"] not in (1, 10) or not VIX_LOW <= d <= VIX_HIGH or r["trade_date"] not in vix:
            continue
        k = (r["volume_threshold"], r["trade_date"])
        cand = (abs(d - VIX_TARGET), r["normalised_expiry"], r, d)
        if k not in pick or cand[:2] < pick[k][:2]:
            pick[k] = cand
    daily = [dict(volume_threshold=thr, trade_date=date, normalised_expiry=x, dte_calendar_days=d, model_iv=100 * r["iv"], india_vix=vix[date],
                  diff=100 * r["iv"] - vix[date], passes_loose=all(passes(r, c, v) for c, v in loose.items()), session_idx=session[date])
             for (thr, date), (_, x, r, d) in sorted(pick.items())]
    by = {(r["volume_threshold"], r["session_idx"]): r for r in daily}
    groups = defaultdict(list)
    for r in daily:
        for g in _labels(regime, session, "NIFTY", r["trade_date"]):
            for subset in ("all", "loose_pass" if r["passes_loose"] else "loose_fail"):
                groups[(r["volume_threshold"], g, subset)].append(r)
    summary = []
    for key, rows in sorted(groups.items()):
        # daily changes need the SAME expiry on the previous session, so contract switches never create a change
        pairs = [(by[k], r) for r in rows if (k := (key[0], r["session_idx"] - 1)) in by and by[k]["normalised_expiry"] == r["normalised_expiry"]]
        dm = [b["model_iv"] - a["model_iv"] for a, b in pairs]
        dv = [b["india_vix"] - a["india_vix"] for a, b in pairs]
        diff = [r["diff"] for r in rows]
        moved = [(m, v) for m, v in zip(dm, dv) if m and v]
        summary.append([*key, len(rows), _q(diff, 0.5), _q(diff, 0.05), _q(diff, 0.95), _q(np.abs(diff), 0.5), _q(np.abs(diff), 0.95),
                        _corr([r["model_iv"] for r in rows], [r["india_vix"] for r in rows]), len(pairs), _corr(dm, dv),
                        sum(m * v > 0 for m, v in moved) / len(moved) if moved else math.nan])
    return summary, daily


def review_validation(con, settings: Settings, run_id: str) -> dict:
    cfg = load_config(settings)
    run_dir = settings.path("audit_dir") / f"variance_pilot_{run_id}"
    check_run_matches_tables(con, settings, run_dir)
    records, tables, _ = build_population(con, settings, cfg)
    session = {str(d): i for d, i in con.execute("SELECT trade_date, session_idx FROM res.va_calendar").fetchall()}
    listed = {(t, str(d), str(x)): k for t, d, x, k in con.execute("SELECT ticker, trade_date, normalised_expiry, list(DISTINCT strike) FROM res.va_obs GROUP BY ALL").fetchall()}
    normal, maturity, dte_days = {}, {}, {}
    for t, d, x, thr, n, T, days in con.execute("SELECT ticker, trade_date, normalised_expiry, volume_threshold, normal_strike_interval, maturity_years, dte_calendar_days "
                                                "FROM res.vp_policy_results WHERE k0_policy = ?", [POLICY]).fetchall():
        k = (t, str(d), str(x))
        normal[(*k, float(thr))], maturity[(*k, float(thr))], dte_days[k] = n, T, days
    regime = regimes(trailing_vol([(t, session[str(d)], str(x), f) for t, d, x, f in con.execute("SELECT DISTINCT ticker, trade_date, normalised_expiry, F FROM res.va_obs").fetchall()]))
    for r in records:
        k3 = (r["ticker"], r["trade_date"], r["normalised_expiry"])
        r["excluded_gap_share"] = gap_split(tables[(*(r[c] for c in CHAIN_KEY), r["volume_threshold"])], listed[k3], normal[(*k3, r["volume_threshold"])])[1]

    # 1. matched thresholds
    at = defaultdict(dict)
    for r in records:
        if r["volume_threshold"] in (1, 10):
            at[tuple(r[c] for c in CHAIN_KEY)][int(r["volume_threshold"])] = r
    groups = defaultdict(list)
    for key, v in at.items():
        for g in _labels(regime, session, key[0], key[2]):
            groups[(key[0], key[1], g)].append(v)
    matched = []
    for key, rows in sorted(groups.items()):
        both = [v for v in rows if len(v) == 2]
        d = [100 * (v[10]["iv"] - v[1]["iv"]) for v in both]
        matched.append([*key, len(both), sum(set(v) == {1} for v in rows), sum(set(v) == {10} for v in rows), _q(d, 0.5), _q(d, 0.05), _q(d, 0.95), _q(np.abs(d), 0.95),
                        max(map(abs, d)) if d else math.nan, _q([v[10]["excluded_gap_share"] - v[1]["excluded_gap_share"] for v in both], 0.5)])

    # 2. gap experiment
    trials = gap_experiment(records, tables, listed, normal, maturity, float(settings.variance_pilot["vp_rate_base"]))
    eg = defaultdict(list)
    for t in trials:
        for g in _labels(regime, session, t["ticker"], t["trade_date"]):
            eg[(t["ticker"], t["maturity_role"], g, bucket(t["achieved_excluded_share"]))].append(t)
    experiment = []
    for key, rows in sorted(eg.items()):
        d = [t["iv_diff"] for t in rows]
        experiment.append([*key, len(rows), len({(t["trade_date"], t["normalised_expiry"]) for t in rows}), _q(d, 0.5), _q(d, 0.05), _q(d, 0.95),
                           _q(np.abs(d), 0.5), _q(np.abs(d), 0.95), sum(abs(x) > 1 for x in d) / len(d)])

    # 3. India VIX
    vix = {str(d): float(c) for d, c in con.execute("SELECT trade_date, median(close) FROM canon.idx_eod WHERE ticker = 'INDIAVIX' AND close > 0 GROUP BY 1").fetchall()}
    vix_summary, vix_daily = vix_comparison(records, vix, dte_days, regime, session, cfg["combined"]["loose"])

    out = run_dir.parent / f"{run_dir.name}_validation"
    out.mkdir(parents=True, exist_ok=True)
    _write(out / "VPV_matched_1_vs_10.csv", ["ticker", "maturity_role", "regime", "n_matched", "n_only_1", "n_only_10", "median_iv_diff", "p05_iv_diff", "p95_iv_diff",
                                             "p95_abs_iv_diff", "max_abs_iv_diff", "median_excluded_share_change"], matched)
    _write(out / "VPV_gap_experiment.csv", ["ticker", "maturity_role", "regime", "excluded_share_bucket", "n_trials", "n_reference_chains", "median_iv_diff", "p05_iv_diff",
                                            "p95_iv_diff", "median_abs_iv_diff", "p95_abs_iv_diff", "share_abs_over_1_vol_pt"], experiment)
    _write(out / "VPV_vix_summary.csv", ["volume_threshold", "regime", "subset", "n_days", "median_diff", "p05_diff", "p95_diff", "median_abs_diff", "p95_abs_diff",
                                         "level_correlation", "n_daily_changes", "change_correlation", "change_sign_agreement"], vix_summary)
    cols = ["volume_threshold", "trade_date", "normalised_expiry", "dte_calendar_days", "model_iv", "india_vix", "diff", "passes_loose"]
    _write(out / "VPV_vix_daily.csv", cols, [[r[c] for c in cols] for r in vix_daily])
    return {"out_dir": str(out), "matched_rows": len(matched), "gap_trials": len(trials), "vix_days": len(vix_daily),
            "note": "" if vix else "No INDIAVIX rows in canon.idx_eod: check the index_names mapping in config/universe.yaml."}
