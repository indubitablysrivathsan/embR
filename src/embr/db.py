"""DuckDB connection, read-only source attachment, SQL file helpers."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb

from .config import ConfigError, Settings

log = logging.getLogger(__name__)

SRC = "src"  # alias of the attached candL database
SCHEMAS = ("stg", "canon", "res", "meta")
SQL_DIR = Path(__file__).resolve().parents[2] / "sql"

META_DDL = """
CREATE TABLE IF NOT EXISTS meta.build_runs (
    run_id VARCHAR PRIMARY KEY, command VARCHAR, config_version VARCHAR,
    started_at TIMESTAMP, finished_at TIMESTAMP, status VARCHAR, detail VARCHAR
);
CREATE TABLE IF NOT EXISTS meta.extraction_manifest (
    run_id VARCHAR, build_ts TIMESTAMP, config_version VARCHAR,
    table_name VARCHAR, source_table VARCHAR,
    filters VARCHAR, params VARCHAR, columns VARCHAR, columns_missing VARCHAR,
    source_rows_total BIGINT, source_rows_filtered BIGINT, staged_rows BIGINT,
    min_trade_date DATE, max_trade_date DATE,
    duration_s DOUBLE, select_sql VARCHAR,
    PRIMARY KEY (run_id, table_name)
);
CREATE TABLE IF NOT EXISTS meta.source_schema (
    run_id VARCHAR, table_name VARCHAR, ordinal_position INTEGER,
    column_name VARCHAR, data_type VARCHAR
);
"""


def connect(settings: Settings, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    path = settings.research_db_path
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    log.info("Opening research database %s%s", path, " (read-only)" if read_only else "")
    return duckdb.connect(str(path), read_only=read_only)


def init_db(con: duckdb.DuckDBPyConnection) -> None:
    for schema in SCHEMAS:
        con.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    for stmt in filter(None, (s.strip() for s in META_DDL.split(";"))):
        con.execute(stmt)


def attach_source(con: duckdb.DuckDBPyConnection, settings: Settings) -> None:
    """Attach the candL database READ_ONLY as ``src``."""
    path = settings.require_source_path()
    if path.resolve() == settings.research_db_path.resolve():
        raise ConfigError("SOURCE_DB_PATH and RESEARCH_DB_PATH are the same file; refusing to continue.")
    already = con.execute("SELECT count(*) FROM duckdb_databases() WHERE database_name = ?", [SRC]).fetchone()[0]
    if already:
        return
    escaped = path.as_posix().replace("'", "''")
    try:
        con.execute(f"ATTACH '{escaped}' AS {SRC} (READ_ONLY)")
    except duckdb.Error as exc:
        raise ConfigError(
            f"Could not attach source database {path} read-only: {exc}. "
            "If another process (e.g. the candL pipeline) holds a write lock, stop it and retry."
        ) from exc
    log.info("Attached source database read-only as '%s'", SRC)


# ---------------------------------------------------------------------------
# SQL files: optional "-- name:" blocks, {{template}} variables, $named params
# ---------------------------------------------------------------------------
_META_RE = re.compile(r"^--\s*(name|table|filter|description):\s*(.*?)\s*$")
_TEMPLATE_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_PARAM_RE = re.compile(r"\$([A-Za-z_]\w*)")


@dataclass
class SqlBlock:
    name: str
    sql: str = ""
    table: str = ""
    filters: list[str] = field(default_factory=list)
    description: str = ""


def split_blocks(text: str, default_name: str) -> list[SqlBlock]:
    blocks: list[SqlBlock] = []
    current: SqlBlock | None = None
    lines: list[str] = []

    def flush() -> None:
        if current is not None:
            current.sql = "\n".join(lines).strip().rstrip(";")
            if re.sub(r"--[^\n]*", "", current.sql).strip():  # skip comment-only blocks
                blocks.append(current)

    for line in text.splitlines():
        m = _META_RE.match(line.strip())
        if m:
            key, value = m.groups()
            if key == "name":
                flush()
                current, lines = SqlBlock(name=value), []
                continue
            if current is None:
                current = SqlBlock(name=default_name)
            if key == "table":
                current.table = value
            elif key == "filter":
                current.filters.append(value)
            else:
                current.description = value
            continue
        if current is None:
            current = SqlBlock(name=default_name)
        lines.append(line)
    flush()
    return blocks


def load_blocks(relative_path: str) -> list[SqlBlock]:
    path = SQL_DIR / relative_path
    if not path.is_file():
        raise FileNotFoundError(f"SQL file not found: {path}")
    return split_blocks(path.read_text(encoding="utf-8"), default_name=path.stem)


def render(sql: str, variables: dict[str, str]) -> str:
    def sub(m: re.Match) -> str:
        key = m.group(1)
        if key not in variables:
            raise KeyError(f"SQL template variable '{{{{{key}}}}}' not provided")
        return str(variables[key])

    return _TEMPLATE_RE.sub(sub, sql)


def used_params(sql: str, params: dict[str, Any]) -> dict[str, Any]:
    stripped = re.sub(r"--[^\n]*", "", sql)  # SQL here never has '--' inside string literals
    names = set(_PARAM_RE.findall(stripped))
    missing = names - params.keys()
    if missing:
        raise KeyError(f"SQL parameter(s) {sorted(missing)} not provided (check config/methodology.yaml)")
    return {k: params[k] for k in names}


def execute_block(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    params: dict[str, Any] | None = None,
    variables: dict[str, str] | None = None,
) -> duckdb.DuckDBPyConnection:
    sql = render(sql, variables or {})
    bound = used_params(sql, params or {})
    return con.execute(sql, bound) if bound else con.execute(sql)


def run_sql_file(
    con: duckdb.DuckDBPyConnection,
    relative_path: str,
    params: dict[str, Any] | None = None,
    variables: dict[str, str] | None = None,
) -> None:
    for block in load_blocks(relative_path):
        log.debug("Running %s [%s]", relative_path, block.name)
        execute_block(con, block.sql, params, variables)


def table_columns(con: duckdb.DuckDBPyConnection, catalog: str, schema: str | None, table: str) -> list[str]:
    q = "SELECT column_name FROM information_schema.columns WHERE table_catalog = ? AND table_name = ?"
    args: list[str] = [catalog, table]
    if schema:
        q += " AND table_schema = ?"
        args.append(schema)
    q += " ORDER BY ordinal_position"
    return [r[0] for r in con.execute(q, args).fetchall()]
