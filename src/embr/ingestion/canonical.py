"""Build canonical views (schema ``canon``) on top of staged tables."""
from __future__ import annotations

import logging

import duckdb

from ..config import Settings
from ..db import run_sql_file

log = logging.getLogger(__name__)

REQUIRED_STAGED: dict[str, tuple[str, ...]] = {
    "options_analytics": ("instrument_type", "ticker", "trade_date", "expiry", "underlying_price"),
    "futures_analytics": ("ticker", "trade_date", "expiry", "underlying_price", "basis"),
    "instruments": ("instrument_key", "instrument_type", "ticker", "expiry", "strike", "option_type"),
    "market_data_daily": ("trade_date", "instrument_key", "close", "last", "settlement_price",
                          "volume", "trade_count", "open_interest", "underlying_price"),
    "market_activity_index": ("trade_date", "index_name", "prev_close", "open", "high", "low",
                              "close", "gain_loss"),
}
VIEW_ORDER = ("idx_eod", "opt_eod", "fut_eod", "monthly_expiries")


class CanonicalError(RuntimeError):
    pass


def preflight(con: duckdb.DuckDBPyConnection) -> None:
    problems = []
    for table, needed in REQUIRED_STAGED.items():
        have = {
            r[0].lower() for r in con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'stg' AND table_name = ?",
                [table]).fetchall()}
        if not have:
            problems.append(f"stg.{table} is not staged (run scripts/build_dataset.py --stage)")
            continue
        gone = [c for c in needed if c not in have]
        if gone:
            problems.append(f"stg.{table} lacks column(s) {gone}")
    if problems:
        raise CanonicalError(
            "Cannot build canonical views:\n  - " + "\n  - ".join(problems) +
            "\nThe canonical SQL in sql/02_canonical assumes the observed source schema; inspect the source "
            "(scripts/init_db.py --inspect) and adjust extract.columns or the view SQL."
        )


def build_ref_index_map(con: duckdb.DuckDBPyConnection, settings: Settings) -> None:
    con.execute("CREATE OR REPLACE TABLE canon.ref_index_map (ticker VARCHAR, index_name_norm VARCHAR)")
    rows = [(t, n.strip().lower()) for t, names in settings.universe.get("index_names", {}).items() for n in names]
    if rows:
        con.executemany("INSERT INTO canon.ref_index_map VALUES (?, ?)", rows)


def build_canonical(con: duckdb.DuckDBPyConnection, settings: Settings) -> None:
    preflight(con)
    build_ref_index_map(con, settings)
    variables = {"option_type": settings.option_type, "future_type": settings.future_type}
    for name in VIEW_ORDER:
        run_sql_file(con, f"02_canonical/{name}.sql", variables=variables)
        n = con.execute(f"SELECT count(*) FROM canon.{name}").fetchone()[0]
        log.info("canon.%s built (%s rows)", name, f"{n:,}")
