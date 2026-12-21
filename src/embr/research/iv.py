"""Per-contract Black-76 implied-volatility stage.

Flow: (1) gate on methodology status, (2) preflight the pre-built normalised views, (3) build
``res.iv_inputs`` from ``sql/04_features/iv_inputs.sql`` (eligibility + flags, nothing deleted),
(4) solve IV for each rate scenario, (5) append to ``res.iv_contract_daily`` and write a summary CSV.

Expiry normalisation is NOT done here: the views named in ``config/methodology.yaml`` (``iv:`` block)
already carry ``normalised_expiry``.
"""
from __future__ import annotations

import csv
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import duckdb
import numpy as np

from ..config import Settings
from ..db import run_sql_file
from ..volatility.iv_solver import NOT_ELIGIBLE, OK, SolverConfig, solve_iv

log = logging.getLogger(__name__)

_IDENT = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*){0,2}$")

REQUIRED_COLUMNS = {
    "iv_opt_view": ("ticker", "trade_date", "instrument_key", "instrument_name", "expiry", "normalised_expiry",
                    "days_to_expiry", "strike", "option_type", "underlying_price", "close", "last",
                    "settlement_price", "volume", "trade_count", "open_interest"),
    "iv_fut_view": ("ticker", "trade_date", "instrument_key", "normalised_expiry", "close"),
    "iv_idx_view": ("ticker", "trade_date", "close"),
}


class IVStageError(RuntimeError):
    pass


@dataclass(frozen=True)
class IVSettings:
    frozen: bool
    version: str
    views: dict[str, str]
    basis: float
    scenarios: tuple[tuple[str, float], ...]  # (label, rate); 'base' first
    solver: SolverConfig

    @classmethod
    def from_settings(cls, settings: Settings) -> "IVSettings":
        iv = settings.methodology.get("iv")
        if not iv:
            raise IVStageError("config/methodology.yaml has no 'iv:' block.")
        views = {k: str(iv[k]) for k in REQUIRED_COLUMNS}
        for k, v in views.items():
            if not _IDENT.match(v):
                raise IVStageError(f"{k}={v!r} is not a valid (optionally qualified) view name.")
        return cls(
            frozen=bool(iv["iv_methodology_frozen"]),
            version=str(iv["iv_methodology_version"]),
            views=views,
            basis=float(iv["iv_day_count_basis"]),
            scenarios=(("base", float(iv["iv_rate_base"])), ("low", float(iv["iv_rate_low"])),
                       ("high", float(iv["iv_rate_high"]))),
            solver=SolverConfig(sigma_min=float(iv["iv_sigma_min"]), sigma_max=float(iv["iv_sigma_max"]),
                                price_tol=float(iv["iv_price_tol"]), sigma_tol=float(iv["iv_sigma_tol"]),
                                max_iter=int(iv["iv_max_iter"])),
        )


def preflight(con: duckdb.DuckDBPyConnection, cfg: IVSettings) -> None:
    problems = []
    for key, needed in REQUIRED_COLUMNS.items():
        view = cfg.views[key]
        try:
            have = {r[0].lower() for r in con.execute(f"DESCRIBE SELECT * FROM {view}").fetchall()}
        except duckdb.Error as exc:
            problems.append(f"{view} ({key}) cannot be read: {exc}")
            continue
        gone = [c for c in needed if c not in have]
        if gone:
            problems.append(f"{view} ({key}) lacks column(s) {gone}")
    if problems:
        raise IVStageError(
            "IV preflight failed:\n  - " + "\n  - ".join(problems) +
            "\nThe normalised views must already exist in the research DB (they are not created by this repo). "
            "If they live under a different qualifier, edit iv_opt_view / iv_fut_view in config/methodology.yaml.")


def build_inputs(con: duckdb.DuckDBPyConnection, settings: Settings, cfg: IVSettings) -> int:
    params = settings.sql_params(["primary"])  # NIFTY, BANKNIFTY only (audit scope)
    run_sql_file(con, "04_features/iv_inputs.sql", params=params, variables=cfg.views)
    n = con.execute("SELECT count(*) FROM res.iv_inputs").fetchone()[0]
    dup = con.execute("SELECT count(*) - count(DISTINCT (instrument_key, trade_date)) FROM res.iv_inputs").fetchone()[0]
    if dup:
        raise IVStageError(
            f"res.iv_inputs has {dup} duplicate (instrument_key, trade_date) rows: a view join is not one-to-one. "
            "Investigate the source views; this stage does not deduplicate.")
    return n


_SELECT = """
SELECT
    $run_id AS run_id, $mver AS methodology_version, $frozen AS methodology_frozen,
    $scn AS rate_scenario, $rate AS rate,
    i.iv_row_id, i.ticker, i.trade_date, i.instrument_key, i.instrument_name,
    i.expiry_raw, i.normalised_expiry, i.dte_norm, i.dte_raw, i.dte_norm / $basis AS tau,
    i.strike, i.option_type, i.moneyness_abs, i.moneyness_band,
    i.underlying_price, i.fut_close, i.close AS premium, i.last, i.settlement_price,
    i.volume, i.trade_count, i.open_interest,
    i.iv_eligible, i.iv_exclusion_reason,
    CASE WHEN i.iv_eligible THEN s.status ELSE '{not_eligible}' END AS solver_status,
    CASE WHEN isnan(s.iv) THEN NULL ELSE s.iv END AS iv,
    s.iterations AS solver_iterations,
    CASE WHEN isnan(s.vega) THEN NULL ELSE s.vega END AS vega,
    CASE WHEN isnan(s.residual) THEN NULL ELSE s.residual END AS price_residual,
    CASE WHEN isnan(s.df) THEN NULL ELSE s.df END AS discount_factor,
    CASE WHEN isnan(s.lower_bound) THEN NULL ELSE s.lower_bound END AS lower_bound,
    CASE WHEN isnan(s.upper_bound) THEN NULL ELSE s.upper_bound END AS upper_bound,
    CASE WHEN isnan(s.time_value) THEN NULL ELSE s.time_value END AS time_value,
    i.is_otm_vs_forward, i.flag_thin_volume, i.flag_close_at_price_floor, i.flag_settle_close_diverge,
    i.flag_underlying_index_mismatch, i.flag_dte_norm_differs_raw, i.has_last,
    i.parity_residual, i.parity_residual_pct_spot, i.parity_flag
FROM res.iv_inputs i
LEFT JOIN iv_solution s USING (iv_row_id)
""".format(not_eligible=NOT_ELIGIBLE)

_LATEST_VIEW = """
CREATE OR REPLACE VIEW res.iv_contract_daily_latest AS
SELECT * FROM res.iv_contract_daily WHERE run_id = (SELECT max(run_id) FROM res.iv_contract_daily)
"""


def _solve_scenario(con: duckdb.DuckDBPyConnection, cfg: IVSettings, rate: float) -> dict[str, np.ndarray]:
    arr = con.execute(
        "SELECT iv_row_id, fut_close, strike, dte_norm, option_type = 'CE' AS is_call, close "
        "FROM res.iv_inputs WHERE iv_eligible ORDER BY iv_row_id").fetchnumpy()
    T = np.asarray(arr["dte_norm"], dtype=float) / cfg.basis
    res = solve_iv(np.asarray(arr["close"], dtype=float), np.asarray(arr["fut_close"], dtype=float),
                   np.asarray(arr["strike"], dtype=float), T, np.asarray(arr["is_call"], dtype=bool), rate, cfg.solver)
    return {"iv_row_id": np.asarray(arr["iv_row_id"], dtype=np.int64), "iv": res.iv,
            "status": res.status.astype(object), "iterations": res.iterations.astype(np.int64),
            "vega": res.vega, "residual": res.residual, "df": res.discount_factor,
            "lower_bound": res.lower_bound, "upper_bound": res.upper_bound, "time_value": res.time_value}


def solve_and_store(con: duckdb.DuckDBPyConnection, settings: Settings, cfg: IVSettings, run_id: str) -> int:
    con.execute("CREATE SCHEMA IF NOT EXISTS res")
    total = 0
    for i, (label, rate) in enumerate(cfg.scenarios):
        sol = _solve_scenario(con, cfg, rate)
        con.register("iv_solution", sol)
        try:
            params = {"run_id": run_id, "mver": cfg.version, "frozen": cfg.frozen, "scn": label,
                      "rate": rate, "basis": cfg.basis}
            if i == 0:
                con.execute(f"CREATE TABLE IF NOT EXISTS res.iv_contract_daily AS {_SELECT} LIMIT 0", params)
            con.execute(f"INSERT INTO res.iv_contract_daily {_SELECT}", params)
        finally:
            con.unregister("iv_solution")
        n_ok = int((sol["status"] == OK).sum())
        log.info("IV scenario %-4s rate=%.4f solved %s/%s eligible rows", label, rate, f"{n_ok:,}", f"{len(sol['iv']):,}")
        total += len(sol["iv"])
    con.execute(_LATEST_VIEW)
    return total


def write_summary(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> Path:
    path = settings.path("audit_dir") / f"iv_summary_{run_id}.csv"
    cur = con.execute(
        """
        SELECT rate_scenario, ticker, moneyness_band, option_type, solver_status, count(*) AS n_rows,
               round(quantile_cont(iv, 0.05), 5) AS iv_p05, round(median(iv), 5) AS iv_median,
               round(quantile_cont(iv, 0.95), 5) AS iv_p95
        FROM res.iv_contract_daily WHERE run_id = ?
        GROUP BY ALL ORDER BY rate_scenario, ticker, moneyness_band, option_type, solver_status
        """, [run_id])
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([d[0] for d in cur.description])
        w.writerows(cur.fetchall())
    return path


def _guard_archived_version(con: duckdb.DuckDBPyConnection, cfg: IVSettings) -> None:
    """A methodology version that has been archived as a baseline is immutable: a new frozen run needs a new version."""
    exists = con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'res' "
                         "AND table_name = 'iv_baseline_registry'").fetchone()[0]
    if not (cfg.frozen and exists):
        return
    hit = con.execute("SELECT label, run_id FROM res.iv_baseline_registry WHERE methodology_version = ?",
                      [cfg.version]).fetchone()
    if hit:
        raise IVStageError(
            f"Methodology version {cfg.version!r} is archived as baseline {hit[0]!r} (run {hit[1]}). It is immutable: "
            "bump iv.iv_methodology_version for any methodological change, or use --allow-unfrozen for exploration.")


def run_iv(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str, allow_unfrozen: bool = False) -> dict:
    cfg = IVSettings.from_settings(settings)
    if not cfg.frozen:
        if not allow_unfrozen:
            raise IVStageError(
                "IV methodology is not frozen (iv.iv_methodology_frozen: false in config/methodology.yaml). "
                "Review research/audit/iv_methodology.md, set the flag to true, or pass --allow-unfrozen for a "
                "clearly-labelled exploratory run.")
        log.warning("Running with an UNFROZEN methodology; rows are stamped methodology_frozen = FALSE.")
    _guard_archived_version(con, cfg)
    preflight(con, cfg)
    n_inputs = build_inputs(con, settings, cfg)
    log.info("res.iv_inputs built (%s rows)", f"{n_inputs:,}")
    n_out = solve_and_store(con, settings, cfg, run_id)
    path = write_summary(con, settings, run_id)
    return {"inputs": n_inputs, "output_rows": n_out, "summary_csv": str(path), "frozen": cfg.frozen}
