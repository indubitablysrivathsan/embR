"""Run tracking in meta.build_runs."""
from __future__ import annotations

import os
from datetime import datetime, timezone

import duckdb


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + os.urandom(2).hex()


def start_run(con: duckdb.DuckDBPyConnection, command: str, config_version: str) -> str:
    run_id = new_run_id()
    con.execute(
        "INSERT INTO meta.build_runs VALUES (?, ?, ?, ?, NULL, 'running', NULL)",
        [run_id, command, config_version, datetime.now(timezone.utc).replace(tzinfo=None)],
    )
    return run_id


def finish_run(con: duckdb.DuckDBPyConnection, run_id: str, status: str, detail: str = "") -> None:
    con.execute(
        "UPDATE meta.build_runs SET finished_at = ?, status = ?, detail = ? WHERE run_id = ?",
        [datetime.now(timezone.utc).replace(tzinfo=None), status, detail[:2000], run_id],
    )
