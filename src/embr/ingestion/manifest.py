"""Extraction manifests: meta.extraction_manifest rows plus a JSON file per run."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb


@dataclass
class ManifestEntry:
    run_id: str
    build_ts: datetime
    config_version: str
    table_name: str
    source_table: str
    filters: list[str]
    params: dict
    columns: list[str]
    columns_missing: list[str]
    source_rows_total: int
    source_rows_filtered: int | None
    staged_rows: int
    min_trade_date: date | None
    max_trade_date: date | None
    duration_s: float
    select_sql: str


def record(con: duckdb.DuckDBPyConnection, e: ManifestEntry) -> None:
    con.execute(
        "INSERT OR REPLACE INTO meta.extraction_manifest VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            e.run_id, e.build_ts.replace(tzinfo=None), e.config_version, e.table_name, e.source_table,
            json.dumps(e.filters), json.dumps(e.params, default=str), json.dumps(e.columns),
            json.dumps(e.columns_missing), e.source_rows_total, e.source_rows_filtered, e.staged_rows,
            e.min_trade_date, e.max_trade_date, round(e.duration_s, 3), e.select_sql,
        ],
    )


def write_json(entries: list[ManifestEntry], manifests_dir: Path, run_id: str) -> Path:
    path = manifests_dir / f"extract_{run_id}.json"
    payload = {
        "run_id": run_id,
        "written_at": datetime.now(timezone.utc).isoformat(),
        "tables": [asdict(e) for e in entries],
    }
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return path
