"""Selective, deterministic extraction from the read-only source into the stg schema."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import duckdb

from ..config import Settings
from ..db import SRC, execute_block, load_blocks, render, table_columns, used_params
from . import manifest

log = logging.getLogger(__name__)


class ExtractionError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExtractSpec:
    table: str
    required: tuple[str, ...]
    order_by: tuple[str, ...]
    # template placeholder -> (source column that must exist, SQL clause appended when it does)
    optional_filters: dict[str, tuple[str, str]] = field(default_factory=dict)

    @property
    def sql_file(self) -> str:
        return f"01_ingestion/extract_{self.table}.sql"


# Order matters: instruments first, the others semi-join against stg.instruments.
SPECS: tuple[ExtractSpec, ...] = (
    ExtractSpec("instruments", ("instrument_key", "instrument_type", "ticker"),
                ("ticker", "expiry", "strike", "option_type", "instrument_key")),
    ExtractSpec("options_analytics", ("ticker", "trade_date", "expiry"),
                ("ticker", "trade_date", "expiry", "strike", "option_type"),
                {"type_filter": ("instrument_type", "AND instrument_type = $option_type")}),
    ExtractSpec("futures_analytics", ("ticker", "trade_date", "expiry"),
                ("ticker", "trade_date", "expiry"),
                {"type_filter": ("instrument_type", "AND instrument_type = $future_type")}),
    ExtractSpec("market_data_daily", ("trade_date", "instrument_key"), ("trade_date", "instrument_key")),
    ExtractSpec("instrument_contract_daily", ("trade_date", "instrument_key"), ("trade_date", "instrument_key")),
    ExtractSpec("market_activity_index", ("trade_date", "index_name"), ("trade_date", "index_name")),
    ExtractSpec("fo_volatility", ("trade_date", "ticker"), ("trade_date", "ticker")),
)
SPEC_BY_TABLE = {s.table: s for s in SPECS}


def _q(col: str) -> str:
    return '"' + col.replace('"', '""') + '"'


def resolve_columns(configured, src_cols: list[str], spec: ExtractSpec) -> tuple[list[str], list[str]]:
    lookup = {c.lower(): c for c in src_cols}
    if configured in (None, "all"):
        selected, missing = list(src_cols), []
    else:
        selected = [lookup[c.lower()] for c in configured if c.lower() in lookup]
        missing = [c for c in configured if c.lower() not in lookup]
    absent_required = [c for c in spec.required if c.lower() not in {s.lower() for s in selected}]
    if absent_required:
        raise ExtractionError(
            f"Source table '{spec.table}' lacks required column(s) {absent_required}. "
            f"Source columns: {src_cols}. Adjust extract.columns in config/settings.yaml or the SQL in "
            f"{spec.sql_file} after inspecting the schema (scripts/init_db.py --inspect)."
        )
    return selected, missing


def extract_table(
    con: duckdb.DuckDBPyConnection,
    settings: Settings,
    spec: ExtractSpec,
    run_id: str,
    groups: list[str] | None = None,
    verify_source_counts: bool | None = None,
) -> manifest.ManifestEntry:
    started = time.perf_counter()
    build_ts = datetime.now(timezone.utc)
    src_cols = table_columns(con, SRC, None, spec.table)
    if not src_cols:
        tables = [r[0] for r in con.execute(
            "SELECT DISTINCT table_name FROM information_schema.tables WHERE table_catalog = ?", [SRC]).fetchall()]
        raise ExtractionError(f"Source table '{spec.table}' not found. Tables present: {sorted(tables)}")

    configured = settings.settings["extract"]["columns"].get(spec.table, "all")
    columns, missing = resolve_columns(configured, src_cols, spec)
    for col in missing:
        log.warning("%s: configured column '%s' not in source; skipped (not invented)", spec.table, col)

    present = {c.lower() for c in src_cols}
    variables = {"src": SRC, "columns": ", ".join(_q(c) for c in columns)}
    for placeholder, (needed_col, clause) in spec.optional_filters.items():
        applied = needed_col.lower() in present
        variables[placeholder] = clause if applied else ""
        if not applied:
            log.info("%s: source has no '%s' column; type filter not applied", spec.table, needed_col)
    order_cols = [c for c in spec.order_by if c.lower() in {x.lower() for x in columns}]
    lookup = {c.lower(): c for c in columns}
    order_clause = "ORDER BY " + ", ".join(_q(lookup[c.lower()]) for c in order_cols) if order_cols else ""

    block = load_blocks(spec.sql_file)[0]
    params = settings.sql_params(groups)
    select_sql = render(block.sql, {**variables, "order_clause": order_clause})
    bound = used_params(select_sql, params)

    log.info("Extracting %s ...", spec.table)
    con.execute(f"DROP TABLE IF EXISTS stg.{spec.table}")
    con.execute(f"CREATE TABLE stg.{spec.table} AS {select_sql}", bound)
    staged = con.execute(f"SELECT count(*) FROM stg.{spec.table}").fetchone()[0]
    total = con.execute(f"SELECT count(*) FROM {SRC}.{spec.table}").fetchone()[0]

    verify = settings.settings["extract"].get("verify_source_counts", True) if verify_source_counts is None else verify_source_counts
    filtered = None
    if verify:
        count_sql = render(block.sql, {**variables, "order_clause": ""})
        filtered = execute_block(con, f"SELECT count(*) FROM ({count_sql})", params, None).fetchone()[0]
        if filtered != staged:
            raise ExtractionError(f"{spec.table}: staged {staged} rows but the source filter yields {filtered}.")

    min_d = max_d = None
    if "trade_date" in lookup:
        min_d, max_d = con.execute(
            f'SELECT min({_q(lookup["trade_date"])}), max({_q(lookup["trade_date"])}) FROM stg.{spec.table}'
        ).fetchone()

    entry = manifest.ManifestEntry(
        run_id=run_id, build_ts=build_ts, config_version=settings.config_version,
        table_name=f"stg.{spec.table}", source_table=spec.table, filters=block.filters,
        params=bound, columns=columns, columns_missing=missing,
        source_rows_total=total, source_rows_filtered=filtered, staged_rows=staged,
        min_trade_date=min_d, max_trade_date=max_d,
        duration_s=time.perf_counter() - started, select_sql=select_sql,
    )
    manifest.record(con, entry)
    log.info("  %s: %s rows staged (source total %s), %s .. %s", spec.table, f"{staged:,}", f"{total:,}", min_d, max_d)
    return entry


def run_extraction(
    con: duckdb.DuckDBPyConnection,
    settings: Settings,
    run_id: str,
    groups: list[str] | None = None,
    tables: list[str] | None = None,
    verify_source_counts: bool | None = None,
) -> list[manifest.ManifestEntry]:
    unknown = set(tables or []) - set(SPEC_BY_TABLE)
    if unknown:
        raise ExtractionError(f"Unknown table(s) {sorted(unknown)}; available: {list(SPEC_BY_TABLE)}")
    entries = [
        extract_table(con, settings, spec, run_id, groups, verify_source_counts)
        for spec in SPECS if not tables or spec.table in tables
    ]
    path = manifest.write_json(entries, settings.path("manifests_dir"), run_id)
    log.info("Manifest written: %s", path)
    return entries
