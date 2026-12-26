"""Read-only final eligibility layer over an existing pilot run: the auditable eligible variance universe (freeze CANDIDATE)."""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict

import duckdb
import yaml

from ..config import Settings
from ..volatility.variance_eligibility import classify, k0_exclusion
from .variance_pilot_eligibility import _q, _write
from .variance_pilot_review import PilotReviewError, check_run_matches_tables
from .variance_pilot_stress import regimes, trailing_vol

# K0 legs straight from the raw observations: highest LISTED strike <= F. Row counts expose duplicates instead of hiding them.
LEGS_SQL = """
SELECT ticker, trade_date, normalised_expiry, CAST(strike AS DOUBLE) AS k0,
       CAST(max(close) FILTER (WHERE option_type = $put) AS DOUBLE), CAST(max(volume) FILTER (WHERE option_type = $put) AS DOUBLE),
       CAST(max(close) FILTER (WHERE option_type = $call) AS DOUBLE), CAST(max(volume) FILTER (WHERE option_type = $call) AS DOUBLE),
       count(*) FILTER (WHERE option_type = $put), count(*) FILTER (WHERE option_type = $call)
FROM res.va_obs WHERE strike <= F
GROUP BY ticker, trade_date, normalised_expiry, strike
QUALIFY row_number() OVER (PARTITION BY ticker, trade_date, normalised_expiry ORDER BY strike DESC) = 1
"""
ID = ["ticker", "maturity_role", "trade_date", "normalised_expiry"]
CHAIN_COLS = ID + ["cycle_current_expiry", "dte_sessions", "dte_group", "population", "regime", "period", "volume_threshold", "estimator_status", "failure_reason", "forward",
                   "k0", "put_close", "put_volume", "call_close", "call_volume", "positive_maturity", "estimator_ok", "k0_eligible", "eligible", "exclusion_reason",
                   "all_reasons", "iv", "variance", "maturity_years", "parity_gap_k0_bps", "parity_forward_diff_bps"]
G = ["population", "ticker", "maturity_role", "volume_threshold", "segment"]


def load_policy(settings: Settings) -> dict:
    with open(settings.root / "config" / "variance_final_eligibility.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def build_chains(con, settings: Settings, pol: dict) -> list[dict]:
    """One record per source chain and wing threshold, expiry-day chains included."""
    sp = settings.sql_params(["primary"])
    rate = float(settings.variance_pilot["vp_rate_base"])
    legs = {(r[0], str(r[1]), str(r[2])): r[3:] for r in con.execute(LEGS_SQL, {"put": sp["put_code"], "call": sp["call_code"]}).fetchall()}
    dup = [k for k, v in legs.items() if v[5] > 1 or v[6] > 1]
    if dup:
        raise PilotReviewError(f"{len(dup)} chains have more than one row per K0 leg, e.g. {dup[:3]}")
    session = {str(d): i for d, i in con.execute("SELECT trade_date, session_idx FROM res.va_calendar").fetchall()}
    regime = regimes(trailing_vol([(t, session[str(d)], str(x), f) for t, d, x, f in
                                   con.execute("SELECT DISTINCT ticker, trade_date, normalised_expiry, F FROM res.va_obs").fetchall()]))
    population = {(p["ticker"], p["maturity_role"]): p["population"] for p in pol["populations"]}
    thresholds = [float(pol["primary_wing_threshold"])] + [float(t) for t in pol["sensitivity_wing_thresholds"]]
    cur = con.execute("""SELECT ticker, maturity_role, trade_date, normalised_expiry, cycle_current_expiry, dte_sessions, dte_group, volume_threshold, status, failure_reason,
                                forward, iv, variance, maturity_years, forward_parity_diff_bps FROM res.vp_policy_results
                         WHERE k0_policy = ? AND volume_threshold IN (SELECT unnest(?)) ORDER BY ALL""", [pol["estimator_k0_policy"], thresholds])
    names = [d[0] for d in cur.description]
    out = []
    for row in cur.fetchall():
        r = dict(zip(names, row))
        key = (r["ticker"], str(r["trade_date"]), str(r["normalised_expiry"]))
        k0, pc, pv, cc, cv = legs.get(key, (None,) * 7)[:5]
        T, F = r["maturity_years"], r["forward"]
        why = k0_exclusion(pc, pv, cc, cv, float(pol["k0_min_volume_each_leg"])) if k0 is not None else "k0_no_strike_at_or_below_forward"
        gap = None
        if k0 is not None and pc and cc and F and T is not None and T > 0:
            gap = 1e4 * abs(cc - pc - 2.718281828459045 ** (-rate * T) * (F - k0)) / F
        date = key[1]
        rec = {c: r.get(c) for c in ID + ["cycle_current_expiry", "dte_sessions", "dte_group", "failure_reason", "forward", "iv", "variance", "maturity_years"]}
        rec.update(trade_date=date, normalised_expiry=key[2], cycle_current_expiry=str(r["cycle_current_expiry"]), volume_threshold=float(r["volume_threshold"]),
                   estimator_status=r["status"], population=population[(r["ticker"], r["maturity_role"])], regime=regime.get((r["ticker"], session[date]), "unknown"),
                   period=next((n for n, (a, b) in pol["stress_periods"].items() if a <= date <= b), "outside_stress_periods"),
                   k0=k0, put_close=pc, put_volume=pv, call_close=cc, call_volume=cv, parity_gap_k0_bps=gap, parity_forward_diff_bps=r["forward_parity_diff_bps"])
        rec.update(classify(T, r["status"], r["failure_reason"], why))
        out.append(rec)
    return out


def segments(records, by_dte=True):
    g = defaultdict(list)
    for r in records:
        head = (r["population"], r["ticker"], r["maturity_role"], r["volume_threshold"])
        names = ["ALL", f"regime:{r['regime']}", f"period:{r['period']}"] + ([f"dte:{r['dte_group']}"] if by_dte else [])
        for s in names:
            g[(*head, s)].append(r)
    return sorted(g.items())


def reconcile(con, records, pol: dict) -> list[list]:
    """Identities that must hold exactly. Each row: check, scope, expected, actual, passed."""
    rows = []
    add = lambda name, scope, a, b: rows.append([name, scope, a, b, a == b])
    n_obs = con.execute("SELECT count(*) FROM (SELECT DISTINCT ticker, trade_date, normalised_expiry FROM res.va_obs)").fetchone()[0]
    n_chain = con.execute("SELECT count(*) FROM (SELECT DISTINCT ticker, trade_date, normalised_expiry FROM res.va_chain)").fetchone()[0]
    for thr in sorted({r["volume_threshold"] for r in records}):
        rs = [r for r in records if r["volume_threshold"] == thr]
        add("chains_in_va_obs_equal_layer", f"thr={thr:g}", n_obs, len({(r["ticker"], r["trade_date"], r["normalised_expiry"]) for r in rs}))
        add("chains_in_va_chain_equal_layer", f"thr={thr:g}", n_chain, len(rs))
        groups = defaultdict(list)
        for r in rs:
            groups[(r["ticker"], r["maturity_role"])].append(r)
        for (t, role), g in sorted(groups.items()):
            scope = f"{t}/{role}/thr={thr:g}"
            pos = [r for r in g if r["positive_maturity"]]
            ok = [r for r in pos if r["estimator_ok"]]
            add("source=expiry_day+positive_maturity", scope, len(g), sum(not r["positive_maturity"] for r in g) + len(pos))
            add("positive=ok+estimator_failures", scope, len(pos), len(ok) + sum(not r["estimator_ok"] for r in pos))
            add("ok=eligible+k0_excluded", scope, len(ok), sum(r["eligible"] for r in g) + sum(not r["k0_eligible"] for r in ok))
    return rows


def outputs(records, pol: dict, min_cycle: int) -> dict:
    summary, regime, reasons, cycles, parity, sens = ([] for _ in range(6))
    for key, g in segments(records):
        pos = [r for r in g if r["positive_maturity"]]
        ok = [r for r in pos if r["estimator_ok"]]
        el = [r for r in g if r["eligible"]]
        row = [*key, len(g), len(g) - len(pos), len(pos), len(ok), len(el), len(el) / len(g), len(el) / len(pos) if pos else None, len(el) / len(ok) if ok else None,
               _q([100 * r["iv"] for r in ok], 0.5), _q([100 * r["iv"] for r in el], 0.5)]
        (regime if key[4].startswith(("regime:", "period:")) else summary).append(row)
        reasons += [[*key, why, n] for why, n in sorted(Counter(r["exclusion_reason"] for r in g if not r["eligible"]).items())]
        per = defaultdict(lambda: [0, 0])
        for r in pos:
            per[r["cycle_current_expiry"]][0] += 1
            per[r["cycle_current_expiry"]][1] += r["eligible"]
        if per:
            cycles.append([*key, len(per), sum(k > 0 for _, k in per.values()), sum(k == 0 for _, k in per.values()), sum(k < min_cycle for _, k in per.values()),
                           min(k / n for n, k in per.values())])
        a = [r["parity_gap_k0_bps"] for r in el if r["parity_gap_k0_bps"] is not None]
        b = [abs(r["parity_forward_diff_bps"]) for r in el if r["parity_forward_diff_bps"] is not None and r["parity_forward_diff_bps"] == r["parity_forward_diff_bps"]]
        parity.append([*key, len(el), _q(a, 0.5), _q(a, 0.95), _q(a, 0.99), _q(b, 0.5), _q(b, 0.95), _q(b, 0.99)])
    primary = float(pol["primary_wing_threshold"])
    by = defaultdict(dict)
    for r in records:
        by[(r["ticker"], r["trade_date"], r["normalised_expiry"])][r["volume_threshold"]] = r
    for other in (float(t) for t in pol["sensitivity_wing_thresholds"]):
        groups = defaultdict(list)
        for v in by.values():
            a = v[primary]
            for s in ("ALL", f"regime:{a['regime']}", f"period:{a['period']}", f"dte:{a['dte_group']}"):
                groups[(a["population"], a["ticker"], a["maturity_role"], s)].append((a, v[other]))
        for key, pairs in sorted(groups.items()):
            both = [(a, b) for a, b in pairs if a["eligible"] and b["eligible"]]
            d = [100 * abs(b["iv"] - a["iv"]) for a, b in both]
            sens.append([*key, primary, other, sum(a["eligible"] for a, _ in pairs), sum(b["eligible"] for _, b in pairs), len(both),
                         sum(a["eligible"] and not b["eligible"] for a, b in pairs), sum(b["eligible"] and not a["eligible"] for a, b in pairs),
                         _q(d, 0.5), _q(d, 0.95), max(d) if d else None])
    head = G + ["n_source", "n_expiry_day", "n_positive_maturity", "n_estimator_ok", "n_eligible", "share_of_source", "share_of_positive_maturity", "share_of_estimator_ok",
                "iv_p50_successful", "iv_p50_eligible"]
    universe = ID + ["population", "cycle_current_expiry", "dte_sessions", "maturity_years", "forward", "k0", "variance", "iv", "volume_threshold"]
    return {
        "VPF_chain_eligibility": (CHAIN_COLS, [[r[c] for c in CHAIN_COLS] for r in records]),
        "VPF_eligibility_summary": (head, summary),
        "VPF_regime_retention": (head, regime),
        "VPF_exclusion_reasons": (G + ["exclusion_reason", "n_chains"], reasons),
        "VPF_cycle_coverage": (G + ["n_cycles", "n_cycles_retained", "n_cycles_lost", "n_cycles_below_min", "min_cycle_share"], cycles),
        "VPF_parity_quality": (G + ["n_eligible", "k0_gap_bps_p50", "k0_gap_bps_p95", "k0_gap_bps_p99", "parity_forward_bps_p50", "parity_forward_bps_p95",
                                    "parity_forward_bps_p99"], parity),
        "VPF_volume_sensitivity": (["population", "ticker", "maturity_role", "segment", "primary_threshold", "other_threshold", "n_eligible_primary", "n_eligible_other",
                                    "n_matched", "n_only_primary", "n_only_other", "abs_iv_diff_p50", "abs_iv_diff_p95", "abs_iv_diff_max"], sens),
        "VPF_eligible_universe": (universe, [[r[c] for c in universe] for r in records if r["eligible"] and r["volume_threshold"] == primary]),
    }


def review_final_eligibility(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> dict:
    pol = load_policy(settings)
    run_dir = settings.path("audit_dir") / f"variance_pilot_{run_id}"
    check_run_matches_tables(con, settings, run_dir)
    records = build_chains(con, settings, pol)
    checks = reconcile(con, records, pol)
    tables = outputs(records, pol, int(settings.variance_pilot["vp_min_chains_cycle"]))
    tables["VPF_reconciliation"] = (["check_name", "scope", "expected", "actual", "passed"], checks)
    out = run_dir.parent / f"{run_dir.name}_final_eligibility"
    out.mkdir(parents=True, exist_ok=True)
    for name, (head, rows) in tables.items():
        _write(out / f"{name}.csv", head, rows)
    _write(out / "VPF_fingerprint.csv", ["file", "md5"], [[f"{n}.csv", hashlib.md5((out / f"{n}.csv").read_bytes()).hexdigest()] for n in sorted(tables)])
    bad = [c for c in checks if not c[4]]
    if bad:
        raise PilotReviewError(f"Reconciliation failed ({len(bad)} checks), see {out / 'VPF_reconciliation.csv'}; first: {bad[:3]}")
    primary = float(pol["primary_wing_threshold"])
    counts = Counter((r["ticker"], r["maturity_role"]) for r in records if r["eligible"] and r["volume_threshold"] == primary)
    return {"out_dir": str(out), "policy": f"{pol['policy_id']} ({pol['status']})", **{f"eligible {t} {w}": n for (t, w), n in sorted(counts.items())}}
