"""Reconcile staged tables against extraction manifests and the source row-count waterfall."""
from __future__ import annotations

import logging

import duckdb

from ..config import Settings
from .audit import ensure_table, insert_rows

log = logging.getLogger(__name__)

LATEST = """
SELECT table_name, source_table, source_rows_total, source_rows_filtered, staged_rows, run_id
FROM meta.extraction_manifest
QUALIFY row_number() OVER (PARTITION BY table_name ORDER BY build_ts DESC) = 1
ORDER BY table_name
"""


def reconcile_counts(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> list[tuple]:
    ensure_table(con)
    rows: list[tuple] = []
    for table, source, total, filtered, staged, mrun in con.execute(LATEST).fetchall():
        try:
            now = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        except duckdb.Error:
            rows.append(("(all)", f"{table} staged_rows_now", None, "FAIL", f"{table} no longer exists (manifest run {mrun})"))
            continue
        status = "INFO" if now == staged else "FAIL"
        rows.append(("(all)", f"{table} staged_rows_now_vs_manifest", float(now), status,
                     f"manifest staged_rows={staged} (run {mrun})"))
        if filtered is None:
            rows.append(("(all)", f"{table} source_filtered_vs_staged", None, "WARN", "source count was skipped at extraction"))
        else:
            rows.append(("(all)", f"{table} source_filtered_vs_staged", float(filtered),
                         "INFO" if filtered == staged else "FAIL",
                         f"waterfall: source_total={total:,} -> filtered={filtered:,} -> staged={staged:,}"))
    insert_rows(con, run_id, settings, "staging_rowcount_reconciliation", "meta.extraction_manifest",
                "meta.extraction_manifest", [(r[0], r[1], r[2], r[3], r[4]) for r in rows])
    return rows
