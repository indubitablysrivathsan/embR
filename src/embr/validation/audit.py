"""Run SQL audit blocks and persist results to res.data_quality_audit."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import duckdb

from ..config import Settings
from ..db import execute_block, load_blocks

log = logging.getLogger(__name__)

AUDIT_DDL = """
CREATE TABLE IF NOT EXISTS res.data_quality_audit (
    run_id VARCHAR, run_ts TIMESTAMP, config_version VARCHAR,
    check_name VARCHAR, source_file VARCHAR, table_name VARCHAR,
    ticker VARCHAR, metric VARCHAR, value DOUBLE, status VARCHAR, detail VARCHAR
)
"""
INSERT = "INSERT INTO res.data_quality_audit VALUES (?,?,?,?,?,?,?,?,?,?,?)"
CHECK_FILES = (
    "03_validation/data_integrity.sql",
    "03_validation/coverage.sql",
    "03_validation/quote_quality.sql",
    "03_validation/futures_basis.sql",
)


def ensure_table(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(AUDIT_DDL)


def insert_rows(con, run_id: str, settings: Settings, check: str, source: str, table: str, rows: list[tuple]) -> None:
    ts = datetime.now(timezone.utc).replace(tzinfo=None)
    payload = [
        (run_id, ts, settings.config_version, check, source, table, r[0], r[1],
         None if r[2] is None else float(r[2]), r[3], r[4])
        for r in rows
    ]
    if payload:
        con.executemany(INSERT, payload)


def run_check_files(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> dict[str, int]:
    """Execute every audit block. A failing block is recorded as a FAIL row, never silently dropped."""
    ensure_table(con)
    params = settings.sql_params()
    counts = {"INFO": 0, "WARN": 0, "FAIL": 0}
    for file in CHECK_FILES:
        for block in load_blocks(file):
            try:
                rows = execute_block(con, block.sql, params).fetchall()
            except Exception as exc:  # noqa: BLE001 - recorded in the audit
                log.error("check %s failed to run: %s", block.name, exc)
                rows = [("(all)", "check_failed_to_run", None, "FAIL", str(exc)[:500])]
            insert_rows(con, run_id, settings, block.name, file, block.table, rows)
            for r in rows:
                counts[r[3]] = counts.get(r[3], 0) + 1
            log.info("check %-40s %4d rows", block.name, len(rows))
    return counts
