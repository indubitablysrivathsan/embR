"""Validation orchestration."""
from __future__ import annotations

import csv
import logging
from pathlib import Path

import duckdb

from ..config import Settings
from ..db import run_sql_file
from ..ingestion.canonical import build_canonical
from . import audit, reconcile

log = logging.getLogger(__name__)


def run_validation(
    con: duckdb.DuckDBPyConnection,
    settings: Settings,
    run_id: str,
    rebuild_canonical: bool = True,
    skip_chain_coverage: bool = False,
) -> dict[str, int]:
    audit.ensure_table(con)
    if rebuild_canonical:
        build_canonical(con, settings)
    reconcile.reconcile_counts(con, settings, run_id)
    if skip_chain_coverage:
        # Chain checks need the table; make sure at least a stale one exists.
        exists = con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='res' "
                             "AND table_name='chain_coverage'").fetchone()[0]
        if not exists:
            raise RuntimeError("--skip-chain-coverage used but res.chain_coverage does not exist yet.")
    else:
        run_sql_file(con, "03_validation/chain_coverage.sql", params=settings.sql_params())
        n = con.execute("SELECT count(*) FROM res.chain_coverage").fetchone()[0]
        log.info("res.chain_coverage built (%s rows)", f"{n:,}")
    counts = audit.run_check_files(con, settings, run_id)
    counts_all = dict(con.execute(
        "SELECT status, count(*) FROM res.data_quality_audit WHERE run_id = ? GROUP BY status", [run_id]).fetchall())
    return {"INFO": 0, "WARN": 0, "FAIL": 0, **counts_all}


def export_audit_csv(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> Path:
    path = settings.path("audit_dir") / f"audit_{run_id}.csv"
    cur = con.execute(
        "SELECT * FROM res.data_quality_audit WHERE run_id = ? ORDER BY status DESC, check_name, ticker, metric", [run_id])
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([d[0] for d in cur.description])
        w.writerows(cur.fetchall())
    return path
