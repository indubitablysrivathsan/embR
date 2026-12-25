"""Model-free implied variance estimator PILOT (per ticker x trade date x normalised expiry x scenario).

Reads the validated audit tables (``res.va_obs`` built by ``embr.research.variance_audit`` from the existing normalised views; no expiry logic is
rebuilt here), evaluates ``embr.volatility.variance_strip.estimate_strip`` for every chain under each volume threshold and rate scenario, and writes
``res.vp_chain_results`` plus CSV outputs. Frozen IV objects and the source views are never modified; only ``res.vp_*`` tables are (re)created.
"""
from __future__ import annotations

import csv
import logging
import math
import re
from pathlib import Path

import duckdb
import numpy as np

from ..config import Settings
from ..db import execute_block, load_blocks
from ..volatility.variance_strip import StripResult, estimate_strip, parity_forward
from . import variance_audit as va
from .variance_pilot_summary import write_pilot_draft

log = logging.getLogger(__name__)
CHECKS_FILE = "07_variance_pilot/10_checks.sql"
_IDENT = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*){0,2}$")


class VariancePilotError(RuntimeError):
    pass


def _cfg(settings: Settings) -> dict:
    cfg = settings.variance_pilot
    if not cfg:
        raise VariancePilotError("config/variance_pilot.yaml is missing or empty.")
    return cfg


def _col(a, dtype=float):
    if np.ma.isMaskedArray(a):
        return np.ma.filled(a.astype(dtype), np.nan) if dtype is float else np.ma.filled(a, None)
    return np.asarray(a, dtype=dtype) if dtype is float else np.asarray(a)


def rate_label(rate: float, base: float) -> str:
    return "base" if math.isclose(rate, base) else f"r{rate:.4f}"


def dte_group(d) -> str:
    return "unknown" if d is None or (isinstance(d, float) and math.isnan(d)) else ("0-5" if d <= 5 else "6-15" if d <= 15 else "16+")


def load_inputs(con: duckdb.DuckDBPyConnection) -> dict:
    cur = con.execute("""
        SELECT ticker, win, trade_date, normalised_expiry, cycle_current_expiry, cycle_next_expiry, dte_sessions, dte_calendar_days,
               strike, option_type, close, volume, prev_close, prev_gap_sessions, F
        FROM res.va_obs ORDER BY ticker, win, trade_date, normalised_expiry, strike, option_type""")
    names = [d[0] for d in cur.description]
    raw = cur.fetchnumpy()
    out = {}
    for n in names:
        if n in ("trade_date", "normalised_expiry", "cycle_current_expiry", "cycle_next_expiry"):
            v = raw[n]
            out[n] = np.ma.filled(v, np.datetime64("NaT", "D")) if np.ma.isMaskedArray(v) else np.asarray(v)
        elif n in ("ticker", "win", "option_type"):
            out[n] = _col(raw[n], object)
        else:
            out[n] = _col(raw[n])
    return out


def chain_slices(a: dict) -> list[tuple[int, int]]:
    n = len(a["strike"])
    if n == 0:
        return []
    change = np.zeros(n, dtype=bool)
    for k in ("ticker", "win", "trade_date", "normalised_expiry"):
        change[1:] |= a[k][1:] != a[k][:-1]
    starts = np.flatnonzero(change | (np.arange(n) == 0))
    return list(zip(starts.tolist(), np.append(starts[1:], n).tolist()))


def prepare_chain(a: dict, s: int, e: int, call_code: str, put_code: str) -> dict:
    strike, typ, close, vol = a["strike"][s:e], a["option_type"][s:e], a["close"][s:e], a["volume"][s:e]
    uniq = np.unique(strike)
    pos = np.searchsorted(uniq, strike)
    is_c, is_p = typ == call_code, typ == put_code
    key = np.stack([pos, is_c.astype(int)], axis=1)
    dup = int(len(key) - len(np.unique(key, axis=0))) if len(key) else 0
    priced = np.isfinite(close) & (close > 0)
    vol0 = np.where(np.isfinite(vol), vol, 0.0)
    stale = priced & np.isfinite(a["prev_close"][s:e]) & (a["prev_gap_sessions"][s:e] == 1) & (close == a["prev_close"][s:e]) & (vol0 == 0)
    P = {k: np.full(uniq.size, np.nan) for k in ("pc", "cc", "pv", "cv")}
    S = {k: np.zeros(uniq.size, dtype=bool) for k in ("ps", "cs")}
    for mask, c, v, st in ((is_p, "pc", "pv", "ps"), (is_c, "cc", "cv", "cs")):
        P[c][pos[mask]] = np.where(priced[mask], close[mask], np.nan)
        P[v][pos[mask]] = vol0[mask]
        S[st][pos[mask]] = stale[mask]
    d = lambda k: a[k][s]
    return dict(strikes=uniq, put=P["pc"], call=P["cc"], put_vol=P["pv"], call_vol=P["cv"], put_stale=S["ps"], call_stale=S["cs"], duplicates=dup,
                n_rows=int(e - s), n_invalid_premium_rows=int((~priced).sum()), n_zero_volume_rows=int((priced & (vol0 == 0)).sum()),
                forward=float(d("F")) if np.isfinite(d("F")) else math.nan, ticker=d("ticker"), win=d("win"), trade_date=d("trade_date"),
                expiry=d("normalised_expiry"), cycle_c=d("cycle_current_expiry"), cycle_n=d("cycle_next_expiry"),
                dte_sessions=float(d("dte_sessions")), dte_cal=float(d("dte_calendar_days")))


def scenario_inputs(chain: dict, threshold: float):
    """Usable premiums for a volume threshold: priced rows with volume >= threshold (threshold 0 = priced only)."""
    pq = np.where(chain["put_vol"] >= threshold, chain["put"], np.nan)
    cq = np.where(chain["call_vol"] >= threshold, chain["call"], np.nan)
    return pq, cq


def contribution_shares(res: StripResult, bands) -> dict:
    out = {}
    for b in bands:
        far = np.abs(res.strikes / res.forward - 1.0) > b
        out[b] = float(res.contribution[far].sum() / res.strip_sum) if res.n_strikes and res.strip_sum > 0 else math.nan
    return out


def warnings_for(res: StripResult, f_parity: float, n_sched: int, cfg: dict) -> tuple[list[str], dict]:
    w, m = [], {}
    if n_sched > 0:
        w.append("scheduled_sessions_in_dte")
    diff_bps = 1e4 * (f_parity - res.forward) / res.forward if math.isfinite(f_parity) and math.isfinite(res.forward) and res.forward > 0 else math.nan
    m["forward_parity_diff_bps"] = diff_bps
    if math.isfinite(diff_bps) and abs(diff_bps) > cfg["vp_warn_forward_diff_bps"]:
        w.append("forward_differs_from_parity")
    m.update(k_min=math.nan, k_max=math.nan, put_lowest_moneyness=math.nan, call_highest_moneyness=math.nan, max_gap=math.nan, max_gap_pct=math.nan,
             max_gap_lower_moneyness=math.nan, stale_share=math.nan)
    if res.n_strikes:
        K, F = res.strikes, res.forward
        gaps = np.diff(K)
        j = int(np.argmax(gaps))
        m.update(k_min=float(K[0]), k_max=float(K[-1]), put_lowest_moneyness=float(K[0] / F - 1), call_highest_moneyness=float(K[-1] / F - 1),
                 max_gap=float(gaps[j]), max_gap_pct=float(gaps[j] / F), max_gap_lower_moneyness=float(K[j] / F - 1), stale_share=res.n_stale_like / res.n_strikes)
        if res.k0_single_leg:
            w.append("k0_single_leg")
        if res.n_strikes < cfg["vp_warn_min_strikes"]:
            w.append("few_strikes")
        if m["max_gap_pct"] > cfg["vp_warn_gap_pct"]:
            w.append("large_strike_gap")
        reach_p, reach_c = -m["put_lowest_moneyness"], m["call_highest_moneyness"]
        if reach_p < cfg["vp_warn_min_wing"] or reach_c < cfg["vp_warn_min_wing"]:
            w.append("narrow_wing")
        if min(reach_p, reach_c) > 0 and max(reach_p, reach_c) / min(reach_p, reach_c) > cfg["vp_warn_wing_ratio"]:
            w.append("asymmetric_wings")
        if m["stale_share"] > cfg["vp_warn_stale_share"]:
            w.append("stale_like_prices")
    return w, m


def evaluate(chain: dict, threshold: float, rate: float, rate_base: float, n_sched: int, cfg: dict) -> tuple[dict, StripResult]:
    basis = cfg["vp_day_count_basis"]
    T = chain["dte_cal"] / basis if math.isfinite(chain["dte_cal"]) else math.nan
    F = chain["forward"]
    pq, cq = scenario_inputs(chain, threshold)
    if chain["duplicates"]:
        res = StripResult("failed", "invalid_input", "duplicate_contract", F, rate, T)
        f_parity = math.nan
    else:
        res = estimate_strip(chain["strikes"], pq, cq, F, rate, T, min_strikes_total=cfg["vp_min_strikes_total"], put_stale=chain["put_stale"], call_stale=chain["call_stale"])
        f_parity = parity_forward(chain["strikes"], pq, cq, rate, T) if math.isfinite(T) and T > 0 else math.nan
    w, m = warnings_for(res, f_parity, n_sched, cfg)
    var_p = iv_p = math.nan
    if math.isfinite(f_parity) and f_parity > 0 and not chain["duplicates"]:
        rp = estimate_strip(chain["strikes"], pq, cq, f_parity, rate, T, min_strikes_total=cfg["vp_min_strikes_total"])
        var_p, iv_p = (rp.variance, rp.implied_vol) if rp.ok else (math.nan, math.nan)
    row = dict(ticker=chain["ticker"], maturity_role=chain["win"], trade_date=chain["trade_date"], normalised_expiry=chain["expiry"],
               cycle_current_expiry=chain["cycle_c"], cycle_next_expiry=chain["cycle_n"], dte_sessions=chain["dte_sessions"], dte_calendar_days=chain["dte_cal"],
               dte_group=dte_group(chain["dte_sessions"]), maturity_years=T, n_scheduled_sessions_in_dte=int(n_sched), volume_threshold=float(threshold),
               rate=float(rate), rate_scenario=rate_label(rate, rate_base), forward=F, forward_parity=f_parity, status=res.status,
               failure_class=res.failure_class, failure_reason=res.failure_reason, variance=res.variance, iv=res.implied_vol, variance_raw=res.variance_raw,
               strip_sum=res.strip_sum, term1=res.term1, forward_correction=res.correction, k0=res.k0, k0_single_leg=bool(res.k0_single_leg),
               n_strikes=res.n_strikes, n_put_strikes=res.n_puts, n_call_strikes=res.n_calls, n_listed_strikes=int(chain["strikes"].size),
               n_rows=chain["n_rows"], n_invalid_premium_rows=chain["n_invalid_premium_rows"], n_zero_volume_priced_rows=chain["n_zero_volume_rows"],
               n_stale_like=res.n_stale_like, duplicate_rows=chain["duplicates"], variance_parity_forward=var_p, iv_parity_forward=iv_p,
               warnings="|".join(w), warning_count=len(w), **m)
    shares = contribution_shares(res, cfg["vp_contribution_bands"]) if res.ok else {}
    for b in cfg["vp_contribution_bands"]:
        row[f"share_beyond_{int(round(100 * b))}pct"] = shares.get(b, math.nan)
    if res.n_strikes:
        row["contrib_put_side"] = float(res.contribution[res.side == "put"].sum())
        row["contrib_call_side"] = float(res.contribution[res.side == "call"].sum())
        row["contrib_k0"] = float(res.contribution[res.side == "k0"].sum())
    else:
        row["contrib_put_side"] = row["contrib_call_side"] = row["contrib_k0"] = math.nan
    return row, res


def _to_table(con, rows: list[dict]) -> None:
    cols = list(rows[0].keys())
    data = {}
    for c in cols:
        vals = [r[c] for r in rows]
        if c in ("trade_date", "normalised_expiry", "cycle_current_expiry", "cycle_next_expiry"):
            data[c] = np.array([np.datetime64("NaT", "us") if v is None or (isinstance(v, np.datetime64) and np.isnat(v)) else v for v in vals], dtype="datetime64[us]")
        elif all(isinstance(v, (bool, np.bool_)) for v in vals):
            data[c] = np.array(vals, dtype=bool)
        elif all(isinstance(v, (int, np.integer)) and not isinstance(v, (bool, np.bool_)) for v in vals):
            data[c] = np.array(vals, dtype=np.int64)
        elif all(isinstance(v, (int, float, np.integer, np.floating)) or v is None for v in vals):
            data[c] = np.array([math.nan if v is None else v for v in vals], dtype=float)
        else:
            data[c] = np.array(vals, dtype=object)
    con.register("vp_rows", data)
    try:
        con.execute("CREATE OR REPLACE TABLE res.vp_chain_results AS SELECT * REPLACE (CAST(trade_date AS DATE) AS trade_date, "
                    "CAST(normalised_expiry AS DATE) AS normalised_expiry, CAST(cycle_current_expiry AS DATE) AS cycle_current_expiry, "
                    "CAST(cycle_next_expiry AS DATE) AS cycle_next_expiry) FROM vp_rows ORDER BY ticker, maturity_role, trade_date, normalised_expiry, volume_threshold, rate")
    finally:
        con.unregister("vp_rows")


def run_estimation(con: duckdb.DuckDBPyConnection, settings: Settings) -> tuple[dict, list[tuple[int, int]], list[dict]]:
    cfg = _cfg(settings)
    call_code, put_code = settings.sql_params(["primary"])["call_code"], settings.sql_params(["primary"])["put_code"]
    a = load_inputs(con)
    slices = chain_slices(a)
    sched = {(d, e): n for d, e, n in con.execute(
        "SELECT p.trade_date, p.normalised_expiry, (SELECT count(*) FROM res.va_calendar c WHERE c.session_source <> 'observed' AND c.trade_date > p.trade_date "
        "AND c.trade_date <= p.normalised_expiry) FROM (SELECT DISTINCT trade_date, normalised_expiry FROM res.va_obs) p").fetchall()}
    base = float(cfg["vp_rate_base"])
    rates = [base] + [float(r) for r in cfg["vp_rate_sensitivity"]]
    rows = []
    for s, e in slices:
        ch = prepare_chain(a, s, e, call_code, put_code)
        n_sched = sched.get((ch["trade_date"].astype("datetime64[D]").astype(object), ch["expiry"].astype("datetime64[D]").astype(object)), 0)
        for thr in cfg["vp_volume_thresholds"]:
            for r in rates:
                rows.append(evaluate(ch, thr, r, base, n_sched, cfg)[0])
    if not rows:
        raise VariancePilotError("No chains in res.va_obs: nothing to estimate.")
    _to_table(con, rows)
    return a, slices, rows


def select_detail_chains(rows: list[dict], cfg: dict) -> list[tuple]:
    """One successful chain per (ticker, role) at the detail threshold and base rate: DTE closest to the target, ties -> latest date."""
    best: dict[tuple, tuple] = {}
    for r in rows:
        if r["rate_scenario"] != "base" or r["volume_threshold"] != float(cfg["vp_detail_threshold"]) or r["status"] != "ok":
            continue
        k = (r["ticker"], r["maturity_role"])
        score = (abs(r["dte_sessions"] - cfg["vp_detail_target_dte_sessions"]), -int(r["trade_date"].astype("datetime64[D]").astype(int)))
        if k not in best or score < best[k][0]:
            best[k] = (score, (r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"]))
    return [v[1] for k, v in sorted(best.items())]


DETAIL_COLS = ["ticker", "maturity_role", "trade_date", "normalised_expiry", "volume_threshold", "rate", "forward", "k0", "maturity_years", "strike", "side",
               "premium", "put_volume", "call_volume", "stale_like", "delta_k", "weight_dk_over_k2", "contribution", "cumulative_contribution",
               "strip_sum", "term1", "forward_correction", "variance"]


def write_detail(a, slices, rows, settings, out_dir: Path) -> int:
    cfg = _cfg(settings)
    sp = settings.sql_params(["primary"])
    picks = select_detail_chains(rows, cfg)
    base = float(cfg["vp_rate_base"])
    n = 0
    with open(out_dir / "VP_strike_detail.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(DETAIL_COLS)
        for s, e in slices:
            key = (a["ticker"][s], a["win"][s], a["trade_date"][s], a["normalised_expiry"][s])
            if key not in picks:
                continue
            ch = prepare_chain(a, s, e, sp["call_code"], sp["put_code"])
            for thr in cfg["vp_volume_thresholds"]:
                _, res = evaluate(ch, thr, base, base, 0, cfg)
                if not res.n_strikes:
                    continue
                pv = {k: v for k, v in zip(ch["strikes"], ch["put_vol"])}
                cv = {k: v for k, v in zip(ch["strikes"], ch["call_vol"])}
                cum = np.cumsum(res.contribution)
                for i in range(res.n_strikes):
                    k = res.strikes[i]
                    w.writerow([ch["ticker"], ch["win"], str(ch["trade_date"])[:10], str(ch["expiry"])[:10], float(thr), base, res.forward, res.k0, res.maturity_years, k, res.side[i],
                                res.premium[i], pv[k] if res.side[i] in ("put", "k0") else "", cv[k] if res.side[i] in ("call", "k0") else "", bool(res.stale_like[i]),
                                res.delta_k[i], res.weight[i], res.contribution[i], cum[i], res.strip_sum, res.term1, res.correction,
                                res.variance if res.ok else res.variance_raw])
                    n += 1
    return n


def run_checks(con, settings: Settings, out_dir: Path) -> dict[str, int]:
    params = settings.sql_params(["primary"])
    ctx = str(_cfg(settings)["vp_context_iv_table"])
    if not _IDENT.match(ctx):
        raise VariancePilotError(f"vp_context_iv_table={ctx!r} is not a valid table name.")
    schema, _, table = ctx.rpartition(".")
    has_ctx = bool(con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = ? AND (? = '' OR table_schema = ?)", [table, schema, schema]).fetchone()[0])
    counts = {}
    for block in load_blocks(CHECKS_FILE):
        if block.name == "VP_iv_context" and not has_ctx:
            log.info("Skipping VP_iv_context: %s not found", ctx)
            continue
        cur = execute_block(con, block.sql, params, {"vp_context_iv_table": ctx})
        data = cur.fetchall()
        with open(out_dir / f"{block.name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow([d[0] for d in cur.description])
            w.writerows(data)
        counts[block.name] = len(data)
        log.info("variance pilot %-28s %s rows", block.name, f"{len(data):,}")
    return counts


def hard_failures(out_dir: Path) -> list[str]:
    with open(out_dir / "VP_validation.csv", newline="", encoding="utf-8") as fh:
        return [f"{r['check_name']} ({r['n_violations']} violations: {r['detail']})" for r in csv.DictReader(fh) if r["passed"] != "True"]


def run_variance_pilot(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str, reuse_audit_tables: bool = False) -> dict:
    cfg = _cfg(settings)
    audit = settings.variance_audit
    if audit.get("va_pair_current_expiry") or audit.get("va_pair_next_expiry"):
        raise VariancePilotError("The pilot needs the all-history audit universe: set va_pair_current_expiry and va_pair_next_expiry to null in config/variance_audit.yaml.")
    if [float(b) for b in cfg["vp_contribution_bands"]] != [0.05, 0.10]:
        raise VariancePilotError("vp_contribution_bands must be [0.05, 0.10]: the VP_* SQL blocks use the columns share_beyond_5pct / share_beyond_10pct.")
    views = va.view_variables(settings)
    va.preflight(con, views)
    if reuse_audit_tables:
        n = con.execute("SELECT count(DISTINCT cycle_current_expiry) FROM res.va_obs").fetchone()[0] if con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'res' AND table_name = 'va_obs'").fetchone()[0] else 0
        if n < 2:
            raise VariancePilotError("--reuse-audit-tables: res.va_obs is missing or holds a single cycle (a pair-restricted run). Rebuild without the flag.")
        built = {"reused_audit_tables": True}
    else:
        built = va.build(con, settings, views)
    a, slices, rows = run_estimation(con, settings)
    out_dir = settings.path("audit_dir") / f"variance_pilot_{run_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    n_detail = write_detail(a, slices, rows, settings, out_dir)
    counts = run_checks(con, settings, out_dir)
    failed = hard_failures(out_dir)
    if failed:
        raise VariancePilotError(f"Variance pilot validation FAILED (CSVs written to {out_dir}):\n  - " + "\n  - ".join(failed))
    draft = write_pilot_draft(out_dir, run_id, cfg)
    return {**built, "chains": len(slices), "result_rows": len(rows), "detail_rows": n_detail, "out_dir": str(out_dir), "blocks": len(counts),
            "validation": "passed", "findings_draft": str(draft)}
