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
    CREATE TABLE instruments (
        instrument_key BIGINT PRIMARY KEY,
        exchange VARCHAR, segment VARCHAR, instrument_id BIGINT,
        instrument_type VARCHAR, ticker VARCHAR, instrument_name VARCHAR,
        isin VARCHAR, series VARCHAR, expiry DATE, strike DOUBLE, option_type VARCHAR
    );

    CREATE TABLE market_data_daily (
        trade_date DATE, instrument_key BIGINT,
        open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, last DOUBLE,
        prev_close DOUBLE, avg_price DOUBLE, volume BIGINT, turnover DOUBLE,
        trade_count BIGINT, open_interest BIGINT, change_in_oi BIGINT,
        settlement_price DOUBLE, underlying_price DOUBLE,
        delivery_qty BIGINT, delivery_pct DOUBLE
    );

    CREATE TABLE options_analytics (
        instrument_type VARCHAR(3), ticker VARCHAR, expiry DATE, trade_date DATE,
        underlying_price DOUBLE, pe_oi DOUBLE, ce_oi DOUBLE, pcr DOUBLE, max_pain DOUBLE,
        PRIMARY KEY (instrument_type, ticker, expiry, trade_date)
    );

    CREATE TABLE futures_analytics (
        instrument_type VARCHAR(3), ticker VARCHAR, expiry DATE, trade_date DATE,
        underlying_price DOUBLE, chng_in_price DOUBLE, chng_price_per DOUBLE,
        chng_oi_per DOUBLE, quadrant VARCHAR, basis DOUBLE, cost_of_carry DOUBLE,
        choi_volume_ratio DOUBLE, days_to_expiry INTEGER,
        PRIMARY KEY (instrument_type, ticker, expiry, trade_date)
    );

    CREATE TABLE market_activity_index (
        trade_date DATE, index_name VARCHAR, prev_close DOUBLE, open DOUBLE,
        high DOUBLE, low DOUBLE, close DOUBLE, gain_loss DOUBLE,
        PRIMARY KEY (trade_date, index_name)
    );

    CREATE TABLE fo_volatility (
        trade_date DATE, ticker VARCHAR,
        underlying_log_return DOUBLE, underlying_daily_vol DOUBLE,
        underlying_annual_vol DOUBLE, futures_log_return DOUBLE,
        futures_daily_vol DOUBLE, futures_annual_vol DOUBLE,
        applicable_daily_vol DOUBLE, applicable_annual_vol DOUBLE,
        PRIMARY KEY (trade_date, ticker)
    );

    CREATE TABLE instrument_contract_daily (
        file_date DATE NOT NULL, trade_date DATE NOT NULL,
        instrument_key BIGINT NOT NULL, lot_size INTEGER, min_lot INTEGER,
        margin_pct DOUBLE, base_price DOUBLE, min_price DOUBLE, max_price DOUBLE,
        settlement_method VARCHAR, exercise_style VARCHAR,
        max_single_txn_qty BIGINT, admission_date DATE,
        PRIMARY KEY (trade_date, instrument_key)
    );
    """)

    key = 0

    # Options and equity instruments + daily market data
    for ticker in TICKERS:
        itype = "STO" if ticker == "RELIANCE" else "IDO"
        for exp in EXPIRIES:
            for k in STRIKES:
                for ot in ("CE", "PE"):
                    key += 1
                    name = f"{ticker}{exp:%y%m%d}{int(k)}{ot}"

                    con.execute("""
                        INSERT INTO instruments (
                            instrument_key, exchange, segment, instrument_id,
                            instrument_type, ticker, instrument_name, isin,
                            series, expiry, strike, option_type
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                    """, [key, "NSE", "FO", key, itype, ticker, name, None, "", exp, k, ot])

                    for d in DATES:
                        intrinsic = max(SPOT - k, 0) if ot == "CE" else max(k - SPOT, 0)
                        close = round(max(intrinsic + 50.0, 0.05), 2)
                        oi, vol = 1000 + key, 10 * (key % 5)

                        con.execute("""
                            INSERT INTO market_data_daily (
                                trade_date, instrument_key, open, high, low, close, last,
                                prev_close, avg_price, volume, turnover, trade_count,
                                open_interest, change_in_oi, settlement_price,
                                underlying_price, delivery_qty, delivery_pct
                            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """, [
                            d, key, close, close, close, close, close,
                            close, close, vol, 0.0, 5, oi, 0,
                            SPOT, SPOT, 0, 0.0
                        ])

    # Per-expiry option aggregates; RELIANCE is STO and filtered out downstream
    con.execute("""
        INSERT INTO options_analytics
        SELECT
            i.instrument_type, i.ticker, i.expiry, m.trade_date,
            any_value(m.underlying_price),
            sum(m.open_interest) FILTER (WHERE i.option_type = 'PE'),
            sum(m.open_interest) FILTER (WHERE i.option_type = 'CE'),
            1.0, 21500
        FROM market_data_daily m
        JOIN instruments i USING (instrument_key)
        WHERE i.instrument_type IN ('IDO', 'STO')
        GROUP BY i.ticker, i.instrument_type, i.expiry, m.trade_date
    """)

    # Row before start_date; should be filtered out
    con.execute("""
        INSERT INTO options_analytics (
            instrument_type, ticker, expiry, trade_date,
            underlying_price, pe_oi, ce_oi, pcr, max_pain
        ) VALUES ('IDO','NIFTY','2016-01-28','2015-12-31',21500,1,1,1,21500)
    """)

    # Futures instruments + daily market data + analytics
    for ticker in ("NIFTY", "BANKNIFTY"):
        for exp in EXPIRIES[2:]:
            key += 1
            name = f"{ticker}FUT{exp:%y%m%d}"

            con.execute("""
                INSERT INTO instruments (
                    instrument_key, exchange, segment, instrument_id,
                    instrument_type, ticker, instrument_name, isin,
                    series, expiry, strike, option_type
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """, [key, "NSE", "FO", key, "IDF", ticker, name, None, "", exp, None, None])

            for d in DATES:
                dte = (exp - d).days
                fut = SPOT * (1 + 0.08 * dte / 365)
                basis = fut - SPOT
                fut_oi = 20000 + key
                fut_vol = 100 * (key % 5)

                con.execute("""
                    INSERT INTO market_data_daily (
                        trade_date, instrument_key, open, high, low, close, last,
                        prev_close, avg_price, volume, turnover, trade_count,
                        open_interest, change_in_oi, settlement_price,
                        underlying_price, delivery_qty, delivery_pct
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, [
                    d, key, fut, fut, fut, fut, fut,
                    fut, fut, fut_vol, 0.0, 5, fut_oi, 0,
                    fut, SPOT, 0, 0.0
                ])

                con.execute("""
                    INSERT INTO futures_analytics (
                        instrument_type, ticker, expiry, trade_date,
                        underlying_price, chng_in_price, chng_price_per,
                        chng_oi_per, quadrant, basis, cost_of_carry,
                        choi_volume_ratio, days_to_expiry
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, [
                    "IDF", ticker, exp, d, SPOT,
                    basis, (basis / SPOT) * 100,
                    0.0, "Long Buildup", basis,
                    basis / SPOT, 0.0, dte
                ])

    # Index activity, volatility and contract metadata
    for d in DATES:
        for ticker, name in TICKERS.items():
            if name:
                con.execute("""
                    INSERT INTO market_activity_index (
                        trade_date, index_name, prev_close, open,
                        high, low, close, gain_loss
                    ) VALUES (?,?,?,?,?,?,?,?)
                """, [d, name, SPOT, SPOT, SPOT, SPOT, SPOT, 0.0])

        con.execute("""
            INSERT INTO market_activity_index (
                trade_date, index_name, prev_close, open,
                high, low, close, gain_loss
            ) VALUES (?,?,?,?,?,?,?,?)
        """, [d, "Some Other Index", 1, 1, 1, 1, 1, 0])

        con.execute("""
            INSERT INTO fo_volatility (
                trade_date, ticker, underlying_log_return,
                underlying_daily_vol, underlying_annual_vol,
                futures_log_return, futures_daily_vol, futures_annual_vol,
                applicable_daily_vol, applicable_annual_vol
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
        """, [d, "NIFTY", None, None, 0.12, None, None, None, None, 0.12])

        con.execute("""
            INSERT INTO instrument_contract_daily (
                file_date, trade_date, instrument_key, lot_size, min_lot,
                margin_pct, base_price, min_price, max_price,
                settlement_method, exercise_style, max_single_txn_qty,
                admission_date
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, [d, d, 1, 50, 50, 10.0, SPOT, SPOT * 0.9, SPOT * 1.1,
              "Physical", "European", 1800, date(2020, 1, 1)])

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
