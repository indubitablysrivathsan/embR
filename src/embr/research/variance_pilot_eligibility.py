"""Read-only eligibility SENSITIVITY review of the k0_two_leg chains of an existing pilot run.

Raw estimator results are never modified: filters are flags computed here and written to CSV. Strike-level quantities are rebuilt from res.va_obs with the
pilot's own estimator, and EVERY k0_two_leg chain at the reviewed thresholds (failures included) is also rebuilt by the independent implementation in
variance_pilot_verify and compared with the stored result. Any mismatch is a hard failure. No threshold or filter is selected.
"""
from __future__ import annotations

import csv
import math
from collections import Counter, defaultdict
from pathlib import Path

import duckdb
import numpy as np
import yaml

from ..config import Settings
from . import variance_pilot as vp
from .variance_pilot_review import PilotReviewError, check_run_matches_tables
from .variance_pilot_verify import reconstruct

POLICY = "k0_two_leg"
EPS = 1e-9
METRIC = {"min_put_strikes": "n_put", "min_call_strikes": "n_call", "max_gap_multiple": "gap_multiple", "max_gap_pct": "gap_pct",
          "max_gap_excess_share": "gap_excess_share", "max_stale_contribution": "stale_contribution", "max_stale_strike_share": "stale_strike_share",
          "max_unchanged_contribution": "unchanged_contribution", "min_put_reach": "put_reach", "min_call_reach": "call_reach"}


def load_config(settings: Settings) -> dict:
    with open(settings.root / "config" / "variance_eligibility.yaml", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    used = set(cfg["single_criteria"]) | {k for c in cfg["combined"].values() for k in c}
    if used - set(METRIC):
        raise PilotReviewError(f"unknown eligibility criteria: {sorted(used - set(METRIC))}")
    return cfg


def passes(m: dict, criterion: str, level: float) -> bool:
    v = m[METRIC[criterion]]
    if not math.isfinite(v):
        return False          # an unmeasurable quantity cannot pass
    return v >= level - EPS if criterion.startswith("min_") else v <= level + EPS


def filter_sets(cfg: dict) -> list[tuple[str, dict]]:
    out = [("all_successful", {})]
    out += [(f"{k}={v}", {k: v}) for k, levels in cfg["single_criteria"].items() for v in levels]
    return out + [(f"combined_{n}", c) for n, c in cfg["combined"].items()]


def independent_gap_excess(raw, F, rc, band) -> tuple[float, float]:
    """Normal listed interval and gap-excess share, rebuilt in plain Python."""
    listed = sorted({r[0] for r in raw})
    near = [k for k in listed if abs(k / F - 1.0) <= band]
    near = near if len(near) >= 2 else listed
    gaps = [round(b - a, 9) for a, b in zip(near, near[1:]) if b - a > 0]
    if not gaps:
        return math.nan, math.nan
    c = Counter(gaps)
    normal = min(c, key=lambda g: (-c[g], g))
    capped = sum(min(dk, normal) / (k * k) * q for (k, q, _), dk in zip(rc["points"], rc["dks"]))
    return normal, (rc["strip_sum"] - capped) / rc["strip_sum"]


def _close(a, b, tol) -> bool:
    a = math.nan if a is None else float(a)
    b = math.nan if b is None else float(b)
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    return math.isclose(a, b, rel_tol=tol, abs_tol=1e-15)


def unchanged_by_strike(a: dict, s: int, e: int, call_code: str, put_code: str) -> dict:
    out = {}
    for i in range(s, e):
        c, p = a["close"][i], a["prev_close"][i]
        out[(float(a["strike"][i]), a["option_type"][i])] = bool(c > 0 and c == p and a["prev_gap_sessions"][i] == 1)
    return out


def strike_table(ch: dict, res, unchanged: dict, call_code: str, put_code: str) -> list[dict]:
    """One dict per included strike: premium, volumes, weights, contributions, gap diagnostics and staleness."""
    normal = ch["normal_interval"]
    pos = np.searchsorted(ch["strikes"], res.strikes)
    rows = []
    for i in range(res.n_strikes):
        k, side, q, dk = float(res.strikes[i]), res.side[i], float(res.premium[i]), float(res.delta_k[i])
        legs = [put_code] if side == "put" else [call_code] if side == "call" else [put_code, call_code]
        rows.append(dict(strike=k, side=side, moneyness=k / res.forward - 1.0, premium=q, put_volume=float(ch["put_vol"][pos[i]]), call_volume=float(ch["call_vol"][pos[i]]),
                         delta_k=dk, gap_below=k - float(res.strikes[i - 1]) if i else math.nan, gap_above=float(res.strikes[i + 1]) - k if i + 1 < res.n_strikes else math.nan,
                         dk_over_normal=dk / normal, weight=float(res.weight[i]), contribution=float(res.contribution[i]),
                         share_of_strip=float(res.contribution[i]) / res.strip_sum, gap_excess_contribution=(dk - min(dk, normal)) / (k * k) * q,
                         stale_like=bool(res.stale_like[i]), unchanged_close=any(unchanged.get((k, t), False) for t in legs)))
    return rows


def chain_metrics(ch: dict, res, row: dict, strikes: list[dict]) -> dict:
    return dict(iv=res.implied_vol, n_put=float(res.n_puts), n_call=float(res.n_calls), n_strikes=float(res.n_strikes),
                gap_multiple=row["max_gap_multiple"], gap_pct=row["max_gap_pct"], max_gap=row["max_gap"], gap_excess_share=row["gap_excess_share_of_strip"],
                gap_excess_share_of_variance=row["gap_excess_share_of_strip"] * res.term1 / res.variance,
                stale_contribution=sum(x["share_of_strip"] for x in strikes if x["stale_like"]), stale_strike_share=row["stale_share"],
                unchanged_contribution=sum(x["share_of_strip"] for x in strikes if x["unchanged_close"]),
                put_reach=-row["put_lowest_moneyness"], call_reach=row["call_highest_moneyness"])


def build_population(con, settings: Settings, cfg: dict) -> tuple[list[dict], dict, dict]:
    """(successful chain records, strike tables by key, reconstruction tallies). Raises on any disagreement with the stored results."""
    vc = settings.variance_pilot
    sp = settings.sql_params(["primary"])
    call_code, put_code = sp["call_code"], sp["put_code"]
    base, tol, band = float(vc["vp_rate_base"]), float(vc["vp_verify_rel_tol"]), float(vc["vp_normal_interval_band"])
    thresholds = [float(t) for t in cfg["thresholds"]]
    stored = {}
    for r in con.execute("""SELECT ticker, maturity_role, trade_date, normalised_expiry, volume_threshold, status, failure_reason, k0, n_put_strikes, n_call_strikes,
                                   variance, iv, gap_excess_share_of_strip FROM res.vp_policy_results WHERE k0_policy = ?""", [POLICY]).fetchall():
        stored[(r[0], r[1], str(r[2]), str(r[3]), float(r[4]))] = r[5:]
    baseline_ok = {(r[0], r[1], str(r[2]), str(r[3]), float(r[4])): r[5] == "ok" for r in con.execute(
        "SELECT ticker, maturity_role, trade_date, normalised_expiry, volume_threshold, status FROM res.vp_chain_results WHERE rate_scenario = 'base'").fetchall()}
    session = {str(d): i for d, i in con.execute("SELECT trade_date, session_idx FROM res.va_calendar").fetchall()}
    a = vp.load_inputs(con)
    records, tables, tally, bad = [], {}, Counter(), []
    for s, e in vp.chain_slices(a):
        ch = vp.prepare_chain(a, s, e, call_code, put_code, band)
        ident = (ch["ticker"], ch["win"], str(ch["trade_date"])[:10], str(ch["expiry"])[:10])
        raw = [(float(a["strike"][i]), a["option_type"][i], float(a["close"][i]), float(a["volume"][i])) for i in range(s, e)]
        unchanged = unchanged_by_strike(a, s, e, call_code, put_code)
        for thr in thresholds:
            key = (*ident, thr)
            st, reason, k0, n_put, n_call, var, iv, excess = stored[key]
            rc = reconstruct(raw, ch["forward"], ch["dte_cal"], base, thr, POLICY, float(vc["vp_day_count_basis"]), int(vc["vp_min_strikes_total"]), call_code, put_code)
            checks = dict(status=st == rc["status"], failure_reason=(reason or None) == rc["reason"], k0=_close(k0, rc["k0"], tol))
            if st == "ok" and rc["status"] == "ok":
                checks.update(otm_counts=(n_put, n_call) == (rc["n_put"], rc["n_call"]), variance=_close(var, rc["var"], tol), iv=_close(iv, rc["iv"], tol),
                              gap_excess=_close(excess, independent_gap_excess(raw, ch["forward"], rc, band)[1], 1e-6) if math.isfinite(excess or math.nan) else True)
                row, res = vp.evaluate(ch, thr, base, base, 0, vc, POLICY)
                strikes = strike_table(ch, res, unchanged, call_code, put_code)
                checks["strike_rows"] = len(strikes) == len(rc["points"]) and all(
                    x["strike"] == p[0] and x["side"] == p[2] and _close(x["premium"], p[1], tol) and _close(x["delta_k"], dk, tol)
                    and _close(x["contribution"], dk / (p[0] * p[0]) * p[1], tol) for x, p, dk in zip(strikes, rc["points"], rc["dks"]))
                checks["estimator_matches_stored"] = _close(res.variance, var, tol)
                m = chain_metrics(ch, res, row, strikes)
                records.append(dict(ticker=ident[0], maturity_role=ident[1], trade_date=ident[2], normalised_expiry=ident[3], volume_threshold=thr,
                                    cycle=str(ch["cycle_c"])[:10], dte_group=vp.dte_group(ch["dte_sessions"]), dte_sessions=ch["dte_sessions"],
                                    session_idx=session[ident[2]], cohort="baseline_ok" if baseline_ok[key] else "recovered", forward=ch["forward"], **m))
                tables[key] = strikes
            for name, ok in checks.items():
                tally[(name, "checked")] += 1
                if not ok:
                    tally[(name, "violations")] += 1
                    bad.append((name, key))
    if bad:
        raise PilotReviewError(f"Independent reconstruction disagrees with the run in {len(bad)} check(s); first: {bad[:5]}")
    return records, tables, tally


def _q(values, q):
    return float(np.quantile(values, q)) if len(values) else math.nan


def _groups(records):
    """(ticker, role, dte_group, threshold) -> records, plus an all-DTE group. Tickers and roles are never pooled."""
    g = defaultdict(list)
    for r in records:
        for d in (r["dte_group"], "ALL"):
            g[(r["ticker"], r["maturity_role"], d, r["volume_threshold"])].append(r)
    return sorted(g.items())


def _change_stats(pairs):
    d = [abs(b["iv"] - a["iv"]) * 100 for a, b in pairs]
    return [len(d), _q(d, 0.5), _q(d, 0.95), _q(d, 0.99), max(d) if d else math.nan, sum(x > 5 for x in d)]


def summarise(records: list[dict], cfg: dict, min_cycle: int, min_group: int):
    summary, cycles, continuity, rejections = [], [], [], []
    sets = filter_sets(cfg)
    ok_by = {(r["ticker"], r["normalised_expiry"], r["volume_threshold"], r["session_idx"]): r for r in records}
    for (ticker, role, dte, thr), rows in _groups(records):
        # consecutive-session pairs: the later day belongs to this group; the earlier day is the same expiry one session before
        pairs = [(ok_by[k], r) for r in rows if (k := (ticker, r["normalised_expiry"], thr, r["session_idx"] - 1)) in ok_by]
        head = [ticker, role, dte, thr]
        for name, crit in sets:
            keep = [all(passes(r, c, v) for c, v in crit.items()) for r in rows]
            flag = {id(r): k for r, k in zip(rows, keep)}
            for cohort in ("all", "baseline_ok", "recovered"):
                sel = [r for r in rows if cohort in ("all", r["cohort"])]
                kept = [r for r in sel if flag[id(r)]]
                out = [r["iv"] * 100 for r in sel if not flag[id(r)]]
                iv = [r["iv"] * 100 for r in kept]
                summary.append(head + [name, cohort, len(sel), len(kept), len(kept) / len(sel) if sel else math.nan, len(kept) < min_group,
                                       _q(iv, 0.05), _q(iv, 0.5), _q(iv, 0.95), _q(iv, 0.99), max(iv) if iv else math.nan, _q(out, 0.5), _q(out, 0.95)]
                               + [_q([r[f] for r in kept], 0.5) for f in ("n_put", "n_call", "gap_multiple", "gap_pct", "gap_excess_share", "gap_excess_share_of_variance",
                                                                        "stale_contribution", "unchanged_contribution", "put_reach", "call_reach")])
            per = defaultdict(lambda: [0, 0])
            for r, k in zip(rows, keep):
                per[r["cycle"]][0] += 1
                per[r["cycle"]][1] += k
            share = [k / n for n, k in per.values()]
            cycles.append(head + [name, len(per), sum(k > 0 for _, k in per.values()), sum(k == 0 for _, k in per.values()),
                                  sum(k < min_cycle for _, k in per.values()), min(share), _q(share, 0.5)])
            both = [(x, y) for x, y in pairs if flag[id(y)] and all(passes(x, c, v) for c, v in crit.items())]
            continuity.append(head + [name, len(pairs)] + _change_stats(both))
        for name, crit in cfg["combined"].items():
            failed = [{c for c, v in crit.items() if not passes(r, c, v)} for r in rows]
            for c, v in crit.items():
                rejections.append(head + [f"combined_{name}", c, v, len(rows), sum(c in f for f in failed), sum(f == {c} for f in failed)])
    return summary, cycles, continuity, rejections


HEAD = ["ticker", "maturity_role", "dte_group", "volume_threshold"]
SUMMARY_COLS = HEAD + ["filter", "cohort", "n_success", "n_pass", "pass_share", "low_sample", "iv_p05", "iv_p50", "iv_p95", "iv_p99", "iv_max", "rejected_iv_p50", "rejected_iv_p95",
                       "n_put_p50", "n_call_p50", "gap_multiple_p50", "gap_pct_p50", "gap_excess_share_p50", "gap_excess_share_of_variance_p50",
                       "stale_contribution_p50", "unchanged_contribution_p50", "put_reach_p50", "call_reach_p50"]
CYCLE_COLS = HEAD + ["filter", "n_cycles_successful", "n_cycles_retained", "n_cycles_lost", "n_cycles_below_min_chains", "min_cycle_pass_share", "median_cycle_pass_share"]
CONTINUITY_COLS = HEAD + ["filter", "n_pairs_unfiltered", "n_pairs_both_pass", "median_abs_change_vol_pts", "p95_abs_change_vol_pts", "p99_abs_change_vol_pts",
                          "max_abs_change_vol_pts", "n_over_5_vol_pts"]
REJECT_COLS = HEAD + ["filter", "criterion", "level", "n_success", "n_failing_criterion", "n_failing_only_this_criterion"]


def select_examples(records: list[dict], cfg: dict) -> dict:
    """Recovered chains of the example groups: extremes of IV and gap excess, the sparsest, and typical ones. Ties break on date and expiry."""
    n = int(cfg["examples_per_kind"])
    groups = {tuple(g) for g in cfg["example_groups"]}
    pool = defaultdict(list)
    for r in records:
        if r["cohort"] == "recovered" and (r["ticker"], r["maturity_role"]) in groups:
            pool[(r["ticker"], r["maturity_role"], r["volume_threshold"])].append(r)
    chosen = defaultdict(list)
    for _, rows in sorted(pool.items()):
        rows = sorted(rows, key=lambda r: (r["trade_date"], r["normalised_expiry"]))
        mid = float(np.median([r["gap_excess_share"] for r in rows]))
        for kind, key in (("highest_iv", lambda r: -r["iv"]), ("lowest_iv", lambda r: r["iv"]), ("highest_gap_excess", lambda r: -r["gap_excess_share"]),
                          ("sparsest", lambda r: (r["n_strikes"], -r["gap_excess_share"])), ("typical_gap_excess", lambda r: abs(r["gap_excess_share"] - mid))):
            for r in sorted(rows, key=key)[:n]:
                chosen[(r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"], r["volume_threshold"])].append(kind)
    return chosen


def _write(path: Path, header, rows) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def review_eligibility(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> dict:
    cfg = load_config(settings)
    run_dir = settings.path("audit_dir") / f"variance_pilot_{run_id}"
    check_run_matches_tables(con, settings, run_dir)
    records, tables, tally = build_population(con, settings, cfg)
    vc = settings.variance_pilot
    summary, cycles, continuity, rejections = summarise(records, cfg, int(vc["vp_min_chains_cycle"]), int(vc["vp_min_chains_group"]))
    out = run_dir.parent / f"{run_dir.name}_eligibility"
    out.mkdir(parents=True, exist_ok=True)
    _write(out / "VPE_summary.csv", SUMMARY_COLS, summary)
    _write(out / "VPE_cycle_coverage.csv", CYCLE_COLS, cycles)
    _write(out / "VPE_continuity.csv", CONTINUITY_COLS, continuity)
    _write(out / "VPE_rejections.csv", REJECT_COLS, rejections)
    combined = [(n, c) for n, c in filter_sets(cfg) if n.startswith("combined_")]
    cols = list(records[0])
    _write(out / "VPE_chain_metrics.csv", cols + [f"pass_{n}" for n, _ in combined],
           [[r[c] for c in cols] + [all(passes(r, k, v) for k, v in crit.items()) for _, crit in combined] for r in records])
    chosen = select_examples(records, cfg)
    by_key = {(r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"], r["volume_threshold"]): r for r in records}
    keys = sorted(chosen)
    ids = ["ticker", "maturity_role", "trade_date", "normalised_expiry", "volume_threshold"]
    extra = ["cycle", "dte_sessions", "forward", "iv", "n_strikes", "gap_excess_share", "gap_multiple", "stale_contribution", "unchanged_contribution"]
    _write(out / "VPE_example_chains.csv", ids + ["selected_as"] + extra, [[*k, "|".join(chosen[k])] + [by_key[k][c] for c in extra] for k in keys])
    scols = list(next(iter(tables.values()))[0]) if tables else []
    _write(out / "VPE_example_strikes.csv", ids + scols, [[*k] + [x[c] for c in scols] for k in keys for x in tables[k]])
    names = sorted({n for n, _ in tally})
    _write(out / "VPE_reconstruction.csv", ["check_name", "n_checked", "n_violations"], [[n, tally[(n, "checked")], tally[(n, "violations")]] for n in names])
    return {"out_dir": str(out), "successful_chain_thresholds": len(records), "example_chains": len(keys), "reconstruction_checks": sum(v for (_, k), v in tally.items() if k == "checked")}
