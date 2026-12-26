"""Read-only: does quality filtering remove stressed periods, and where does gap excess come from? No filter is selected.

Gap split per included strike (additive): weight dk = capped at the normal interval + listing part (the listed grid itself is wider)
+ exclusion part (listed strikes exist in between but were not used). dk_listed is the same spacing formula on every listed strike.
Stress regime: trailing realised volatility of the futures close (returns between consecutive sessions of the SAME contract, up to and
including the trade date), ranked within ticker over the whole sample. It is backward-looking, independent of the option estimate, and diagnostic only.
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from ..config import Settings
from .variance_pilot_eligibility import POLICY, _q, _write, build_population, filter_sets, load_config, passes
from .variance_pilot_review import check_run_matches_tables

WINDOW, MIN_RETURNS = 20, 15
STRESS_PCT, ELEVATED_PCT = 0.90, 0.70
PERIODS = {"covid_2020": ("2020-02-15", "2020-06-30")}     # calendar assumption, reported beside the data-driven regimes
EXCLUDED_LEVELS = (0.10, 0.25, 0.50)


def listed_spacing(listed: np.ndarray) -> dict:
    d = np.empty(len(listed))
    d[1:-1] = (listed[2:] - listed[:-2]) / 2.0
    d[0], d[-1] = listed[1] - listed[0], listed[-1] - listed[-2]
    return dict(zip(listed.tolist(), d.tolist()))


def gap_split(strikes: list[dict], listed: list[float], normal: float) -> tuple[float, float]:
    """(listing share, exclusion share) of the strip sum."""
    spacing = listed_spacing(np.array(sorted(listed), dtype=float))
    listing = excluded = 0.0
    for x in strikes:
        per_dk = x["contribution"] / x["delta_k"]
        capped = min(x["delta_k"], normal)
        on_grid = max(capped, min(x["delta_k"], spacing[x["strike"]]))
        listing += (on_grid - capped) * per_dk
        excluded += (x["delta_k"] - on_grid) * per_dk
    total = sum(x["contribution"] for x in strikes)
    return listing / total, excluded / total


def trailing_vol(rows) -> dict:
    """rows: (ticker, session_idx, expiry, futures close). Returns {(ticker, session_idx): annualised trailing vol}."""
    price = {(t, i, x): f for t, i, x, f in rows if f is not None and f > 0}
    returns = defaultdict(dict)
    for (t, i, x), f in sorted(price.items()):
        if i not in returns[t] and (t, i - 1, x) in price:          # sorted by expiry, so the nearest contract wins
            returns[t][i] = math.log(f / price[(t, i - 1, x)])
    out = {}
    for t, i in {(t, i) for t, i, _ in price}:
        r = [returns[t][j] for j in range(i - WINDOW + 1, i + 1) if j in returns[t]]
        if len(r) >= MIN_RETURNS:
            out[(t, i)] = float(np.std(r, ddof=1)) * math.sqrt(252)
    return out


def regimes(vol: dict) -> dict:
    cuts = {t: [_q([v for (u, _), v in vol.items() if u == t], q) for q in (ELEVATED_PCT, STRESS_PCT)] for t in {t for t, _ in vol}}
    return {(t, i): "stress" if v > cuts[t][1] else "elevated" if v > cuts[t][0] else "normal" for (t, i), v in vol.items()}


def review_stress(con, settings: Settings, run_id: str) -> dict:
    cfg = load_config(settings)
    run_dir = settings.path("audit_dir") / f"variance_pilot_{run_id}"
    check_run_matches_tables(con, settings, run_dir)
    records, tables, _ = build_population(con, settings, cfg)
    session = {str(d): i for d, i in con.execute("SELECT trade_date, session_idx FROM res.va_calendar").fetchall()}
    listed, normal = {}, {}
    for t, d, x, k in con.execute("SELECT ticker, trade_date, normalised_expiry, list(DISTINCT strike) FROM res.va_obs GROUP BY ALL").fetchall():
        listed[(t, str(d), str(x))] = k
    for t, d, x, thr, n in con.execute("SELECT ticker, trade_date, normalised_expiry, volume_threshold, normal_strike_interval FROM res.vp_policy_results WHERE k0_policy = ?", [POLICY]).fetchall():
        normal[(t, str(d), str(x), float(thr))] = n
    futures = con.execute("SELECT DISTINCT ticker, trade_date, normalised_expiry, F FROM res.va_obs").fetchall()
    regime = regimes(trailing_vol([(t, session[str(d)], str(x), f) for t, d, x, f in futures]))

    def labels(t, date):
        names = [regime.get((t, session[date]), "unknown"), "ALL"]
        return names + [n for n, (a, b) in PERIODS.items() if a <= date <= b]

    for r in records:
        key = (r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"], r["volume_threshold"])
        k3 = (r["ticker"], r["trade_date"], r["normalised_expiry"])
        r["listing_gap_share"], r["excluded_gap_share"] = gap_split(tables[key], listed[k3], normal[(*k3, r["volume_threshold"])])

    # eligible = every chain with positive maturity, so clustering of outright FAILURES in stress is visible too
    eligible = defaultdict(int)
    for t, role, date, thr in con.execute("SELECT ticker, maturity_role, trade_date, volume_threshold FROM res.vp_policy_results "
                                          "WHERE k0_policy = ? AND failure_reason IS DISTINCT FROM 'nonpositive_maturity'", [POLICY]).fetchall():
        for g in labels(t, str(date)):
            eligible[(t, role, float(thr), g)] += 1
    groups = defaultdict(list)
    for r in records:
        for g in labels(r["ticker"], r["trade_date"]):
            groups[(r["ticker"], r["maturity_role"], r["volume_threshold"], g)].append(r)

    sets = [(n, c) for n, c in filter_sets(cfg) if n == "all_successful" or n.startswith(("combined_", "max_gap_excess_share", "max_gap_multiple"))]
    retention, sources = [], []
    for key in sorted(eligible):
        rows = groups.get(key, [])
        tests = [(n, lambda r, c=c: all(passes(r, k, v) for k, v in c.items())) for n, c in sets]
        tests += [(f"max_excluded_gap_share={v}", lambda r, v=v: r["excluded_gap_share"] <= v + 1e-9) for v in EXCLUDED_LEVELS]
        for name, ok in tests:
            kept = [r for r in rows if ok(r)]
            retention.append([*key, name, eligible[key], len(rows), len(kept), len(rows) / eligible[key], len(kept) / len(rows) if rows else math.nan,
                              len(kept) / eligible[key], _q([100 * r["iv"] for r in rows], 0.5), _q([100 * r["iv"] for r in kept], 0.5)])
        sources.append([*key, len(rows)] + [_q([r[f] for r in rows], 0.5) for f in ("gap_excess_share", "listing_gap_share", "excluded_gap_share")])

    out = run_dir.parent / f"{run_dir.name}_stress"
    out.mkdir(parents=True, exist_ok=True)
    head = ["ticker", "maturity_role", "volume_threshold", "regime"]
    _write(out / "VPS_retention_by_regime.csv", head + ["filter", "n_eligible", "n_success", "n_pass", "success_share_of_eligible", "pass_share_of_success",
                                                        "pass_share_of_eligible", "iv_p50_successful", "iv_p50_passing"], retention)
    _write(out / "VPS_gap_source.csv", head + ["n_success", "gap_excess_share_p50", "listing_gap_share_p50", "excluded_gap_share_p50"], sources)
    cols = ["ticker", "maturity_role", "trade_date", "normalised_expiry", "volume_threshold", "iv", "gap_excess_share", "listing_gap_share", "excluded_gap_share"]
    _write(out / "VPS_chain_gap_source.csv", cols + ["regime"], [[r[c] for c in cols] + [labels(r["ticker"], r["trade_date"])[0]] for r in records])
    return {"out_dir": str(out), "retention_rows": len(retention), "chains": len(records)}
