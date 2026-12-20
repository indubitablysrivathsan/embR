"""Make the hand-built research objects reproducible from the repo.

``ref.expiry_date_map`` and the normalised / monthly-window views were created interactively in the research
DB. ``export_research_views`` writes their exact stored definitions (and the map rows) to
``sql/02_canonical/research_views.sql`` WITHOUT re-deriving any logic; ``build_research_views`` replays that file.
Nothing here normalises expiry itself.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from pathlib import Path

import duckdb

from ..db import SQL_DIR, execute_block, split_blocks

log = logging.getLogger(__name__)

MAP_TABLE = "ref.expiry_date_map"
# dependency order: normalised views first, windows on top
VIEW_ORDER = ("opt_eod_normalised", "fut_eod_normalised", "opt_monthly_1m", "opt_monthly_3m")
RELATIVE_PATH = "02_canonical/research_views.sql"

_CREATE = re.compile(r"^\s*CREATE\s+(OR\s+REPLACE\s+)?VIEW\s+\S+\s+AS\s+", re.IGNORECASE)


class ResearchViewsError(RuntimeError):
    pass


def _literal(value, dtype: str) -> str:
    if value is None:
        return f"CAST(NULL AS {dtype})"
    if isinstance(value, (dt.date, dt.datetime)):
        text = value.isoformat()
    else:
        text = str(value)
    return f"CAST('{text.replace(chr(39), chr(39) * 2)}' AS {dtype})"


def _map_statement(con: duckdb.DuckDBPyConnection) -> tuple[str, int]:
    cols = con.execute(f"DESCRIBE SELECT * FROM {MAP_TABLE}").fetchall()
    names, types = [c[0] for c in cols], [c[1] for c in cols]
    order = ", ".join(names)
    rows = con.execute(f"SELECT * FROM {MAP_TABLE} ORDER BY {order}").fetchall()
    if not rows:
        raise ResearchViewsError(f"{MAP_TABLE} is empty; refusing to export an empty expiry map.")
    values = ",\n    ".join("(" + ", ".join(_literal(v, t) for v, t in zip(r, types)) + ")" for r in rows)
    sql = (f"CREATE OR REPLACE TABLE {MAP_TABLE} AS\nSELECT * FROM (VALUES\n    {values}\n) AS t({', '.join(names)})")
    return sql, len(rows)


def export_research_views(con: duckdb.DuckDBPyConnection, out_path: Path | None = None) -> tuple[Path, list[str]]:
    """Write the file; returns (path, list of view names exported). Missing views are reported, not invented."""
    out_path = out_path or (SQL_DIR / RELATIVE_PATH)
    map_sql, n_map = _map_statement(con)
    found = {
        r[0]: r[1] for r in con.execute(
            "SELECT view_name, sql FROM duckdb_views() WHERE NOT internal AND schema_name = 'main' "
            "AND database_name = current_database() AND view_name IN (SELECT unnest(?))", [list(VIEW_ORDER)]).fetchall()}
    missing = [v for v in VIEW_ORDER if v not in found]
    if missing:
        log.warning("Views not found in the research DB and NOT exported: %s", missing)
    parts = [
        "-- Exported by scripts/export_research_views.py from the research database. DO NOT hand-edit the logic here;\n"
        "-- re-export instead. View bodies are DuckDB's stored definitions, replayed unchanged.\n"
        f"-- exported_at: {dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ}   map_rows: {n_map}   "
        f"views: {', '.join(v for v in VIEW_ORDER if v in found) or 'none'}   missing: {', '.join(missing) or 'none'}\n",
        "-- name: schema_ref\nCREATE SCHEMA IF NOT EXISTS ref;\n",
        f"-- name: expiry_date_map\n-- table: {MAP_TABLE}\n{map_sql};\n",
    ]
    for name in VIEW_ORDER:
        if name not in found:
            continue
        body = _CREATE.sub("", found[name].strip().rstrip(";"), count=1)
        if body == found[name].strip().rstrip(";"):
            raise ResearchViewsError(f"Unrecognised stored SQL for view {name!r}: {found[name][:120]}")
        parts.append(f"-- name: {name}\nCREATE OR REPLACE VIEW main.{name} AS\n{body};\n")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts), encoding="utf-8")
    return out_path, [v for v in VIEW_ORDER if v in found]


def build_research_views(con: duckdb.DuckDBPyConnection, path: Path | None = None) -> None:
    path = path or (SQL_DIR / RELATIVE_PATH)
    if not path.is_file():
        raise ResearchViewsError(f"{path} not found; run scripts/export_research_views.py against the research DB first.")
    con.execute("CREATE SCHEMA IF NOT EXISTS ref")
    for block in split_blocks(path.read_text(encoding="utf-8"), default_name=path.stem):
        log.debug("Running %s [%s]", path.name, block.name)
        execute_block(con, block.sql)
