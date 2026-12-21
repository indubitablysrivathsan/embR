"""Run sql/05_iv_validation/iv_checks.sql against res.iv_contract_daily and write one CSV per block."""
from __future__ import annotations

import csv
import logging
from pathlib import Path

import duckdb

from ..config import Settings
from ..db import execute_block, load_blocks

log = logging.getLogger(__name__)
SQL_FILE = "05_iv_validation/iv_checks.sql"


class IVValidationError(RuntimeError):
    pass


def latest_run_id(con: duckdb.DuckDBPyConnection) -> str:
    exists = con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='res' "
                         "AND table_name='iv_contract_daily'").fetchone()[0]
    if not exists:
        raise IVValidationError("res.iv_contract_daily does not exist; run scripts/run_research.py iv first.")
    row = con.execute("SELECT max(run_id) FROM res.iv_contract_daily WHERE methodology_frozen").fetchone()
    if row[0] is None:
        row = con.execute("SELECT max(run_id) FROM res.iv_contract_daily").fetchone()
        if row[0] is None:
            raise IVValidationError("res.iv_contract_daily is empty.")
        log.warning("No frozen IV run exists; validating the latest EXPLORATORY run %s.", row[0])
    return row[0]


def run_iv_validation(con: duckdb.DuckDBPyConnection, settings: Settings, iv_run_id: str | None = None) -> dict:
    iv_run_id = iv_run_id or latest_run_id(con)
    n = con.execute("SELECT count(*) FROM res.iv_contract_daily WHERE run_id = ?", [iv_run_id]).fetchone()[0]
    if not n:
        raise IVValidationError(f"No rows for run_id {iv_run_id!r} in res.iv_contract_daily.")
    out_dir: Path = settings.path("audit_dir") / f"iv_validation_{iv_run_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    params = {**settings.sql_params(["primary"]), "iv_run_id": iv_run_id}
    rows_per_block: dict[str, int] = {}
    for block in load_blocks(SQL_FILE):
        cur = execute_block(con, block.sql, params)
        rows = cur.fetchall()
        with open(out_dir / f"{block.name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow([d[0] for d in cur.description])
            w.writerows(rows)
        rows_per_block[block.name] = len(rows)
        log.info("iv validation %-22s %s rows", block.name, f"{len(rows):,}")
    return {"iv_run_id": iv_run_id, "out_dir": str(out_dir), "rows": rows_per_block}
