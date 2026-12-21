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
VIEW_ORDER = ("opt_eod_normalised", "fut_eod_normalised", "monthly_expiry_windows", "opt_monthly_1m", "opt_monthly_3m")
DATA_TABLES_IN_MAIN = ("monthly_expiry_windows",)  # if this is a base table rather than a view, its rows are exported
RELATIVE_PATH = "02_canonical/research_views.sql"
# Objects that the main file's views depend on but that an older export omitted. Replayed BEFORE the main file.
WINDOWS_RELATIVE_PATH = "02_canonical/research_windows.sql"

_CREATE = re.compile(r"^\s*CREATE\s+(OR\s+REPLACE\s+)?VIEW\s+\S+\s+AS\s+", re.IGNORECASE)


def portable_catalog(sql: str, db_name: str) -> str:
    """'research.x' -> 'main.x' so a replay does not depend on the database FILE name (the catalog name)."""
    return re.sub(rf'(?<![\w."]){re.escape(db_name)}\.(?=[A-Za-z_"])', "main.", sql)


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


def _map_statement(con: duckdb.DuckDBPyConnection, table: str = MAP_TABLE) -> tuple[str, int]:
    cols = con.execute(f"DESCRIBE SELECT * FROM {table}").fetchall()
    names, types = [c[0] for c in cols], [c[1] for c in cols]
    order = ", ".join(names)
    rows = con.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()
    if not rows:
        raise ResearchViewsError(f"{table} is empty; refusing to export an empty table.")
    values = ",\n    ".join("(" + ", ".join(_literal(v, t) for v, t in zip(r, types)) + ")" for r in rows)
    sql = (f"CREATE OR REPLACE TABLE {table} AS\nSELECT * FROM (VALUES\n    {values}\n) AS t({', '.join(names)})")
    return sql, len(rows)


def export_research_views(con: duckdb.DuckDBPyConnection, out_path: Path | None = None,
                          only: tuple[str, ...] | None = None) -> tuple[Path, list[str]]:
    """Write the file; returns (path, list of view names exported). Missing views are reported, not invented."""
    out_path = out_path or (SQL_DIR / (WINDOWS_RELATIVE_PATH if only else RELATIVE_PATH))
    if only:
        unknown = [o for o in only if o not in VIEW_ORDER]
        if unknown:
            raise ResearchViewsError(f"--only accepts {list(VIEW_ORDER)}; got {unknown}")
    map_sql, n_map = ("", 0) if only else _map_statement(con)
    found = {
        r[0]: r[1] for r in con.execute(
            "SELECT view_name, sql FROM duckdb_views() WHERE NOT internal AND schema_name = 'main' "
            "AND database_name = current_database() AND view_name IN (SELECT unnest(?))", [list(VIEW_ORDER)]).fetchall()}
    db_name = con.execute("SELECT current_database()").fetchone()[0]
    found = {k: portable_catalog(v, db_name) for k, v in found.items()}
    table_stmts = {}
    for t in DATA_TABLES_IN_MAIN:
        if t not in found and con.execute("SELECT count(*) FROM duckdb_tables() WHERE schema_name = 'main' AND table_name = ? "
                                          "AND database_name = current_database()", [t]).fetchone()[0]:
            table_stmts[t] = _map_statement(con, f"main.{t}")[0]
    if only:
        found = {k: v for k, v in found.items() if k in only}
        table_stmts = {k: v for k, v in table_stmts.items() if k in only}
    wanted = [v for v in VIEW_ORDER if not only or v in only]
    missing = [v for v in wanted if v not in found and v not in table_stmts]
    if missing:
        log.warning("Views not found in the research DB and NOT exported: %s", missing)
    parts = [
        "-- Exported by scripts/export_research_views.py from the research database. DO NOT hand-edit the logic here;\n"
        "-- re-export instead. View bodies are DuckDB's stored definitions, replayed unchanged.\n"
        f"-- exported_at: {dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ}   map_rows: {n_map}   "
        f"views: {', '.join(v for v in VIEW_ORDER if v in found) or 'none'}   tables: {', '.join(table_stmts) or 'none'}   missing: {', '.join(missing) or 'none'}\n",
    ]
    if not only:
        parts += ["-- name: schema_ref\nCREATE SCHEMA IF NOT EXISTS ref;\n",
                  f"-- name: expiry_date_map\n-- table: {MAP_TABLE}\n{map_sql};\n"]
    for name in wanted:
        if name in table_stmts:
            parts.append(f"-- name: {name}\n-- table: main.{name}\n{table_stmts[name]};\n")
            continue
        if name not in found:
            continue
        body = _CREATE.sub("", found[name].strip().rstrip(";"), count=1)
        if body == found[name].strip().rstrip(";"):
            raise ResearchViewsError(f"Unrecognised stored SQL for view {name!r}: {found[name][:120]}")
        parts.append(f"-- name: {name}\nCREATE OR REPLACE VIEW main.{name} AS\n{body};\n")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts), encoding="utf-8")
    return out_path, [v for v in wanted if v in found or v in table_stmts]


def build_research_views(con: duckdb.DuckDBPyConnection, path: Path | None = None) -> None:
    """Replay research objects. With no explicit path: research_windows.sql (if present) first, then research_views.sql."""
    paths = [path] if path else [p for p in (SQL_DIR / WINDOWS_RELATIVE_PATH,) if p.is_file()] + [SQL_DIR / RELATIVE_PATH]
    missing = [p for p in paths if not p.is_file()]
    if missing:
        raise ResearchViewsError(f"{missing[0]} not found; run scripts/export_research_views.py against the research DB first.")
    con.execute("CREATE SCHEMA IF NOT EXISTS ref")
    for p in paths:
        for block in split_blocks(p.read_text(encoding="utf-8"), default_name=p.stem):
            log.debug("Running %s [%s]", p.name, block.name)
            execute_block(con, block.sql)
