"""Synthetic candL-like source database for tests (never touches a real source)."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest

from embr.config import PROJECT_ROOT, load_settings
from embr.db import attach_source, connect, init_db

DATES = [date(2024, 1, d) for d in (1, 2, 3)]
EXPIRIES = [date(2024, 1, 4), date(2024, 1, 11), date(2024, 1, 25), date(2024, 2, 29)]
STRIKES = [21000.0 + 100 * i for i in range(11)]
SPOT = 21500.0
TICKERS = {"NIFTY": "Nifty 50", "BANKNIFTY": "Nifty Bank", "RELIANCE": None}


def build_source(path: Path) -> None:
    con = duckdb.connect(str(path))
    con.execute("""
    CREATE TABLE instruments (instrument_key BIGINT, instrument_type VARCHAR, ticker VARCHAR, instrument_name VARCHAR,
        series VARCHAR, expiry DATE, strike DOUBLE, option_type VARCHAR);
    CREATE TABLE market_data_daily (trade_date DATE, instrument_key BIGINT, close DOUBLE, last DOUBLE,
        settlement_price DOUBLE, volume BIGINT, trade_count BIGINT, open_interest BIGINT, underlying_price DOUBLE);
    CREATE TABLE options_analytics (instrument_type VARCHAR, ticker VARCHAR, expiry DATE, trade_date DATE,
        underlying_price DOUBLE, pe_oi DOUBLE, ce_oi DOUBLE, pcr DOUBLE, max_pain DOUBLE);
    CREATE TABLE futures_analytics (instrument_type VARCHAR, ticker VARCHAR, expiry DATE, trade_date DATE,
        underlying_price DOUBLE, basis DOUBLE, days_to_expiry INTEGER);
    CREATE TABLE market_activity_index (trade_date DATE, index_name VARCHAR, prev_close DOUBLE, open DOUBLE,
        high DOUBLE, low DOUBLE, close DOUBLE, gain_loss DOUBLE);
    CREATE TABLE fo_volatility (trade_date DATE, ticker VARCHAR, underlying_annual_vol DOUBLE);
    CREATE TABLE instrument_contract_daily (trade_date DATE, instrument_key BIGINT, lot_size INTEGER);
    """)
    key = 0
    for ticker in TICKERS:
        itype = "STO" if ticker == "RELIANCE" else "IDO"
        for exp in EXPIRIES:
            for k in STRIKES:
                for ot in ("CE", "PE"):
                    key += 1
                    name = f"{ticker}{exp:%y%m%d}{int(k)}{ot}"
                    con.execute("INSERT INTO instruments VALUES (?,?,?,?,?,?,?,?)", [key, itype, ticker, name, "", exp, k, ot])
                    for d in DATES:
                        intrinsic = max(SPOT - k, 0) if ot == "CE" else max(k - SPOT, 0)
                        close = round(max(intrinsic + 50.0, 0.05), 2)
                        oi, vol = 1000 + key, 10 * (key % 5)
                        con.execute("INSERT INTO market_data_daily VALUES (?,?,?,?,?,?,?,?,?)",
                                    [d, key, close, close, SPOT, vol, 5, oi, SPOT])
    # Per-expiry aggregates derived from the per-strike data; RELIANCE is STO (filtered out)
    con.execute("""
        INSERT INTO options_analytics
        SELECT CASE WHEN i.ticker = 'RELIANCE' THEN 'STO' ELSE 'IDO' END, i.ticker, i.expiry, m.trade_date, any_value(m.underlying_price),
               sum(m.open_interest) FILTER (WHERE i.option_type = 'PE'), sum(m.open_interest) FILTER (WHERE i.option_type = 'CE'), 1.0, 21500
        FROM market_data_daily m JOIN instruments i USING (instrument_key)
        WHERE i.instrument_type IN ('IDO', 'STO') GROUP BY i.ticker, i.instrument_type, i.expiry, m.trade_date""")
    # Row before start_date (must be filtered out)
    con.execute("INSERT INTO options_analytics VALUES ('IDO','NIFTY','2016-01-28','2015-12-31',21500,1,1,1,21500)")
    # Futures: instruments + market data + analytics
    for ticker in ("NIFTY", "BANKNIFTY"):
        for exp in EXPIRIES[2:]:
            key += 1
            con.execute("INSERT INTO instruments VALUES (?,?,?,?,?,?,?,?)", [key, "IDF", ticker, f"{ticker}FUT{exp:%y%m%d}", "", exp, None, None])
            for d in DATES:
                dte = (exp - d).days
                fut = SPOT * (1 + 0.08 * dte / 365)
                con.execute("INSERT INTO market_data_daily VALUES (?,?,?,?,?,?,?,?,?)", [d, key, fut, fut, fut, 100, 10, 5000, SPOT])
                con.execute("INSERT INTO futures_analytics VALUES ('IDF',?,?,?,?,?,?)", [ticker, exp, d, SPOT, fut - SPOT, dte])
    for d in DATES:
        for ticker, name in TICKERS.items():
            if name:
                con.execute("INSERT INTO market_activity_index VALUES (?,?,?,?,?,?,?,?)", [d, name, SPOT, SPOT, SPOT, SPOT, SPOT, 0.0])
        con.execute("INSERT INTO market_activity_index VALUES (?,?,?,?,?,?,?,?)", [d, "Some Other Index", 1, 1, 1, 1, 1, 0])
        con.execute("INSERT INTO fo_volatility VALUES (?,?,?)", [d, "NIFTY", 0.12])
        con.execute("INSERT INTO instrument_contract_daily VALUES (?,?,?)", [d, 1, 50])
    con.close()


@pytest.fixture()
def settings(tmp_path):
    src = tmp_path / "source.duckdb"
    build_source(src)
    env = {"SOURCE_DB_PATH": str(src), "RESEARCH_DB_PATH": str(tmp_path / "research.duckdb")}
    s = load_settings(root=PROJECT_ROOT, env=env)
    # keep generated manifests/audit files out of the repo
    import dataclasses
    return dataclasses.replace(s, root=tmp_path) if _stage_config(tmp_path) else s


def _stage_config(tmp_path: Path) -> bool:
    import shutil
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config")
    return True


@pytest.fixture()
def con(settings):
    c = connect(settings)
    init_db(c)
    attach_source(c, settings)
    yield c
    c.close()
