"""Model-free implied variance FEASIBILITY audit (no estimator).

Builds ``res.va_calendar`` (NSE trading sessions), ``res.va_obs`` (two monthly windows, trading-session DTE,
forward = normalised futures close), ``res.va_chain`` and ``res.va_chain_liq``; then runs every block of
``sql/06_variance_feasibility/10_checks.sql`` and writes one CSV per block. Nothing is dropped, interpolated or repaired.
The frozen IV v1.0.0 objects are never touched, and maturity here is trading sessions, not ACT/365.
"""
from __future__ import annotations

import csv
import logging
import re
from pathlib import Path

import duckdb

from ..config import Settings
from ..db import execute_block, load_blocks, run_sql_file
from .variance_summary import write_findings_draft

log = logging.getLogger(__name__)

BUILD_FILES = ("06_variance_feasibility/00_build_calendar.sql", "06_variance_feasibility/01_build_obs.sql",
               "06_variance_feasibility/02_build_chain.sql", "06_variance_feasibility/03_build_cycles.sql")
CHECKS_FILE = "06_variance_feasibility/10_checks.sql"

_IDENT = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*){0,2}$")

REQUIRED = {
    "va_opt_view_current": ("ticker", "trade_date", "normalised_expiry", "window_start_expiry", "window_end_expiry", "instrument_key",
                            "strike", "option_type", "close", "last", "settlement_price", "volume", "trade_count", "open_interest"),
    "va_opt_view_all": ("ticker", "trade_date", "expiry", "normalised_expiry", "instrument_key", "strike", "option_type", "close", "last",
                        "settlement_price", "volume", "trade_count", "open_interest"),
    "va_fut_view": ("ticker", "trade_date", "normalised_expiry", "instrument_key", "close"),
    "va_windows_view": ("ticker", "current_expiry", "previous_expiry"),
    "va_cal_idx_view": ("ticker", "trade_date"),
    "va_cal_fut_view": ("ticker", "trade_date"),
    "va_expiry_map_view": ("ticker", "raw_expiry", "normalised_expiry"),
}


class VarianceAuditError(RuntimeError):
    pass


def view_variables(settings: Settings) -> dict[str, str]:
    cfg = settings.variance_audit
    if not cfg:
        raise VarianceAuditError("config/variance_audit.yaml is missing or empty.")
    out = {}
    for key in REQUIRED:
        v = str(cfg[key])
        if not _IDENT.match(v):
            raise VarianceAuditError(f"{key}={v!r} is not a valid (optionally qualified) view name.")
        out[key] = v
    return out


def preflight(con: duckdb.DuckDBPyConnection, views: dict[str, str]) -> None:
    problems = []
    for key, needed in REQUIRED.items():
        try:
            have = {r[0].lower() for r in con.execute(f"DESCRIBE SELECT * FROM {views[key]}").fetchall()}
        except duckdb.Error as exc:
            problems.append(f"{views[key]} ({key}) cannot be read: {exc}")
            continue
        gone = [c for c in needed if c not in have]
        if gone:
            problems.append(f"{views[key]} ({key}) lacks column(s) {gone}")
    if problems:
        raise VarianceAuditError("Variance audit preflight failed:\n  - " + "\n  - ".join(problems) +
                                 "\nIf the objects live elsewhere, edit the va_*_view entries in config/methodology.yaml.")


def build(con: duckdb.DuckDBPyConnection, settings: Settings, views: dict[str, str]) -> dict[str, int]:
    con.execute("CREATE SCHEMA IF NOT EXISTS res")
    params = settings.sql_params(["primary"])
    for f in BUILD_FILES:
        run_sql_file(con, f, params=params, variables=views)
    n_cal, = con.execute("SELECT count(*) FROM res.va_calendar").fetchone()
    n_obs, dup = con.execute("SELECT count(*), count(*) - count(DISTINCT (instrument_key, trade_date)) FROM res.va_obs").fetchone()
    n_all, = con.execute("SELECT count(*) FROM res.va_obs_all").fetchone()
    if not n_cal:
        raise VarianceAuditError("res.va_calendar is empty: no trade dates in the calendar source views.")
    if not n_obs:
        raise VarianceAuditError("res.va_obs is empty: check the window views, ticker scope and the configured maturity pair "
                                 f"({settings.variance_audit.get('va_pair_current_expiry')} / {settings.variance_audit.get('va_pair_next_expiry')}).")
    if dup:
        raise VarianceAuditError(
            f"res.va_obs has {dup} duplicate (instrument_key, trade_date) rows: an input view is not one-to-one "
            "(options, futures or monthly_expiry_windows). Fix the source; this audit does not deduplicate.")
    n_chain, = con.execute("SELECT count(*) FROM res.va_chain").fetchone()
    n_sched, = con.execute("SELECT count(*) FROM res.va_calendar WHERE session_source <> 'observed'").fetchone()
    return {"calendar_sessions": n_cal, "scheduled_sessions": n_sched, "candidate_observations": n_all,
            "observations": n_obs, "chains": n_chain}


def run_checks(con: duckdb.DuckDBPyConnection, settings: Settings, views: dict[str, str], run_id: str) -> tuple[Path, dict[str, int]]:
    out_dir = settings.path("audit_dir") / f"variance_feasibility_{run_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    params = settings.sql_params(["primary"])
    rows_per_block: dict[str, int] = {}
    for block in load_blocks(CHECKS_FILE):
        cur = execute_block(con, block.sql, params, views)
        rows = cur.fetchall()
        with open(out_dir / f"{block.name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow([d[0] for d in cur.description])
            w.writerows(rows)
        rows_per_block[block.name] = len(rows)
        log.info("variance audit %-28s %s rows", block.name, f"{len(rows):,}")
    with open(out_dir / "index.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["block", "rows", "description"])
        for b in load_blocks(CHECKS_FILE):
            w.writerow([b.name, rows_per_block[b.name], b.description])
    return out_dir, rows_per_block


VALIDATION_BLOCKS = ("A_pair_validation", "A_cycle_validation")


def pair_validation_failures(out_dir: Path) -> list[str]:
    """Failed hard checks in the pair and cycle validation blocks (empty list = all passed)."""
    failed = []
    for block in VALIDATION_BLOCKS:
        with open(out_dir / f"{block}.csv", newline="", encoding="utf-8") as fh:
            failed += [f"{block}: {r['check_name']} ({r['n_violations']} violations: {r['detail']})"
                       for r in csv.DictReader(fh) if r["passed"] != "True"]
    return failed


def run_variance_audit(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> dict:
    views = view_variables(settings)
    preflight(con, views)
    built = build(con, settings, views)
    out_dir, rows = run_checks(con, settings, views, run_id)
    failed = pair_validation_failures(out_dir)
    if failed:
        raise VarianceAuditError(f"Maturity-pair/cycle validation FAILED (CSVs written to {out_dir}):\n  - " + "\n  - ".join(failed))
    draft = write_findings_draft(out_dir, run_id)
    return {**built, "out_dir": str(out_dir), "blocks": len(rows), "rows_per_block": rows, "pair_validation": "passed", "findings_draft": str(draft)}
