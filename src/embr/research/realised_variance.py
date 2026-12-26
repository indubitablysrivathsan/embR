"""Join the frozen eligible implied variance to subsequently realised index variance. Read-only on the database; writes CSV only.

Realised prices enter only here (the forward label). The implied values are read from the frozen pilot run and never recomputed from them.
rv_status describes the price horizon for every chain; status additionally requires implied eligibility, and only status OK gets a spread.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from collections import Counter

import duckdb
import yaml

from ..config import Settings
from ..volatility import realised_variance as rv
from .variance_final_eligibility import build_chains, load_policy
from .variance_pilot_eligibility import _write
from .variance_pilot_review import PilotReviewError, check_run_matches_tables

COLUMNS = ["run_id", "policy_id", "method_id", "ticker", "maturity_role", "population", "trade_date", "normalised_expiry", "dte_calendar_days", "dte_sessions", "dte_group",
           "year", "period", "regime", "maturity_years", "implied_eligible", "eligibility_exclusion_reason", "implied_variance", "implied_volatility", "implied_volatility_pct",
           "start_index_close", "expiry_index_close", "n_expected_returns", "n_observed_returns", "max_abs_log_return", "realised_variance_sum", "realised_variance_annualised",
           "realised_volatility", "realised_volatility_pct", "variance_spread", "volatility_spread", "rv_status", "status", "failure_reason", "warnings"]


def load_config(settings: Settings) -> dict:
    with open(settings.root / "config" / "realised_variance.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_index(con, tickers) -> dict:
    cols = {r[0] for r in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'canon' AND table_name = 'idx_eod'").fetchall()}
    missing = {"ticker", "trade_date", "close"} - cols
    if missing:
        raise PilotReviewError(f"canon.idx_eod lacks column(s) {sorted(missing)}")
    prev = "CAST(prev_close AS DOUBLE)" if "prev_close" in cols else "NULL"
    out = {}
    for t in tickers:
        rows = con.execute(f"SELECT CAST(trade_date AS DATE), CAST(close AS DOUBLE), {prev} FROM canon.idx_eod WHERE ticker = ? ORDER BY ALL", [t]).fetchall()
        if not rows:
            raise PilotReviewError(f"canon.idx_eod has no rows for {t}")
        out[t] = rv.prepare_series(rows)
    return out


def build_observations(con, settings: Settings, run_id: str, cfg: dict) -> list[dict]:
    pol = load_policy(settings)
    if pol["policy_id"] != cfg["frozen_policy_id"]:
        raise PilotReviewError(f"eligibility policy is {pol['policy_id']}, expected the frozen {cfg['frozen_policy_id']}")
    check_run_matches_tables(con, settings, settings.path("audit_dir") / f"variance_pilot_{run_id}")
    primary = float(pol["primary_wing_threshold"])
    chains = [c for c in build_chains(con, settings, pol) if c["volume_threshold"] == primary]
    counts = Counter(f"{c['ticker']}/{c['maturity_role']}" for c in chains if c["eligible"])
    expected = cfg.get("expected_eligible")
    if expected and dict(counts) != expected:
        raise PilotReviewError(f"eligible universe differs from the frozen counts: got {dict(sorted(counts.items()))}, expected {expected}")
    sessions = [r[0] for r in con.execute("SELECT CAST(trade_date AS DATE) FROM res.va_calendar ORDER BY 1").fetchall()]
    index = load_index(con, sorted({c["ticker"] for c in chains}))
    cache, out = {}, []
    for c in chains:
        t, start, end = c["ticker"], dt.date.fromisoformat(c["trade_date"]), dt.date.fromisoformat(c["normalised_expiry"])
        if (t, start, end) not in cache:
            cache[(t, start, end)] = rv.horizon(start, end, sessions, index[t], basis=float(cfg["day_count_basis"]), warn_abs_return=float(cfg["warn_abs_log_return"]),
                                                warn_prev_close_tol=float(cfg["warn_prev_close_rel_tol"]))
        h = cache[(t, start, end)]
        iv2, iv = (c["variance"], c["iv"]) if c["estimator_ok"] and c["positive_maturity"] else (None, None)
        if not c["positive_maturity"]:
            status, why = rv.NONPOSITIVE_MATURITY, c["exclusion_reason"]
        elif not c["eligible"]:
            status, why = rv.INELIGIBLE, c["exclusion_reason"]
        else:
            status, why = h["status"], h["failure_reason"]
        ok = status == rv.OK
        if ok and c["maturity_years"] is not None and abs(c["maturity_years"] - h["maturity_years"]) > 1e-12:
            raise PilotReviewError(f"maturity mismatch for {t} {start} {end}: implied {c['maturity_years']}, realised {h['maturity_years']}")
        out.append(dict(
            run_id=run_id, policy_id=pol["policy_id"], method_id=cfg["method_id"], ticker=t, maturity_role=c["maturity_role"], population=c["population"],
            trade_date=c["trade_date"], normalised_expiry=c["normalised_expiry"], dte_calendar_days=(end - start).days, dte_sessions=c["dte_sessions"],
            dte_group=c["dte_group"], year=start.year, period=c["period"], regime=c["regime"], maturity_years=h["maturity_years"], implied_eligible=c["eligible"],
            eligibility_exclusion_reason=c["exclusion_reason"], implied_variance=iv2, implied_volatility=iv, implied_volatility_pct=None if iv is None else 100 * iv,
            start_index_close=h["start_close"], expiry_index_close=h["expiry_close"], n_expected_returns=h["n_expected"], n_observed_returns=h["n_observed"],
            max_abs_log_return=h["max_abs_return"], realised_variance_sum=h["rv_sum"], realised_variance_annualised=h["rv_annualised"],
            realised_volatility=h["rv_volatility"], realised_volatility_pct=None if h["rv_volatility"] is None else 100 * h["rv_volatility"],
            variance_spread=iv2 - h["rv_annualised"] if ok else None, volatility_spread=iv - h["rv_volatility"] if ok else None,
            rv_status=h["status"], status=status, failure_reason=why, warnings="|".join(h["warnings"])))
    out.sort(key=lambda r: (r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"]))
    return out


def output_dir(settings: Settings, run_id: str):
    return settings.path("audit_dir") / f"realised_variance_{run_id}"


def build(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> dict:
    cfg = load_config(settings)
    rows = build_observations(con, settings, run_id, cfg)
    out = output_dir(settings, run_id)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "RV_observations.csv"
    _write(path, COLUMNS, [[r[c] for c in COLUMNS] for r in rows])
    md5 = hashlib.md5(path.read_bytes()).hexdigest()
    _write(out / "RV_fingerprint.csv", ["file", "md5"], [[path.name, md5]])
    return {"out_dir": str(out), "observations": len(rows), "md5": md5, **{f"status {k}": v for k, v in sorted(Counter(r["status"] for r in rows).items())}}
