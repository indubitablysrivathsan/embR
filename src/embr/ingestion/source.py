"""Source schema inspection and inventory (read-only)."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone

import duckdb

from ..config import Settings
from ..db import SRC, execute_block, load_blocks, table_columns

log = logging.getLogger(__name__)


def inspect_schema(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> dict[str, list[tuple]]:
    """Snapshot the source schema into meta.source_schema and a JSON file; warn on config drift."""
    blocks = {b.name: b for b in load_blocks("00_source/inspect_schema.sql")}
    tables = execute_block(con, blocks["source_tables"].sql, variables={"src": SRC}).fetchall()
    cols = execute_block(con, blocks["source_columns"].sql, variables={"src": SRC}).fetchall()
    con.execute("DELETE FROM meta.source_schema WHERE run_id = ?", [run_id])
    con.executemany("INSERT INTO meta.source_schema VALUES (?, ?, ?, ?, ?)", [(run_id, *c) for c in cols])

    schema: dict[str, list[tuple]] = {}
    for t, pos, name, dtype in cols:
        schema.setdefault(t, []).append((name, dtype))
    log.info("Source tables (%d): %s", len(tables), ", ".join(t[0] for t in tables))

    configured = settings.settings["extract"]["columns"]
    for table, wanted in configured.items():
        if table not in schema:
            log.warning("Expected source table '%s' not found", table)
            continue
        if wanted != "all":
            have = {n.lower() for n, _ in schema[table]}
            gone = [c for c in wanted if c.lower() not in have]
            if gone:
                log.warning("%s: configured columns not in source: %s", table, gone)

    path = settings.path("manifests_dir") / f"source_schema_{run_id}.json"
    path.write_text(json.dumps(
        {"run_id": run_id, "tables": {t: [{"column": n, "type": d} for n, d in c] for t, c in schema.items()}},
        indent=2), encoding="utf-8")
    log.info("Schema snapshot written: %s", path)
    return schema


def source_inventory(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> dict:
    """Row counts and date ranges for every source table, plus the inventory SQL blocks."""
    result: dict = {"run_id": run_id, "tables": {}, "blocks": {}}
    names = [r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_catalog = ? ORDER BY 1", [SRC]).fetchall()]
    for t in names:
        entry: dict = {"rows": con.execute(f'SELECT count(*) FROM {SRC}."{t}"').fetchone()[0]}
        if "trade_date" in table_columns(con, SRC, None, t):
            lo, hi = con.execute(f'SELECT min(trade_date), max(trade_date) FROM {SRC}."{t}"').fetchone()
            entry.update(min_trade_date=lo, max_trade_date=hi)
        result["tables"][t] = entry
        log.info("  %-28s %14s rows  %s", t, f"{entry['rows']:,}", entry.get("min_trade_date", ""))

    params = settings.sql_params()
    for block in load_blocks("00_source/source_inventory.sql"):
        try:
            cur = execute_block(con, block.sql, params, {"src": SRC})
            header = [d[0] for d in cur.description]
            rows = cur.fetchall()
            result["blocks"][block.name] = {"columns": header, "rows": rows}
            log.info("inventory[%s]: %d rows", block.name, len(rows))
        except (duckdb.Error, KeyError) as exc:
            log.warning("inventory block '%s' skipped: %s", block.name, exc)
            result["blocks"][block.name] = {"error": str(exc)}

    path = settings.path("manifests_dir") / f"source_inventory_{run_id}.json"
    path.write_text(json.dumps(result, indent=2, default=lambda o: o.isoformat() if isinstance(o, (date, datetime)) else str(o)),
                    encoding="utf-8")
    log.info("Inventory written: %s", path)
    return result
