import json

import pytest

from embr.ingestion.canonical import CanonicalError, build_canonical
from embr.ingestion.extract import ExtractionError, ExtractSpec, extract_table, run_extraction
from embr.ingestion.source import inspect_schema, source_inventory
from embr.runs import start_run


def _run(con, settings, **kw):
    return run_extraction(con, settings, start_run(con, "test", settings.config_version), **kw)


def test_extraction_filters_and_manifest(con, settings):
    entries = {e.source_table: e for e in _run(con, settings)}
    n_opt = con.execute("SELECT count(*) FROM stg.options_analytics").fetchone()[0]
    assert n_opt == 2 * 4 * 3  # per-expiry aggregates: NIFTY+BANKNIFTY, expiries, dates (RELIANCE/STO and 2015 row excluded)
    assert con.execute("SELECT count(*) FROM stg.market_data_daily m JOIN stg.instruments i USING (instrument_key) WHERE i.instrument_type='IDO'").fetchone()[0] == 2 * 4 * 11 * 2 * 3
    assert con.execute("SELECT count(*) FROM stg.options_analytics WHERE ticker='RELIANCE' OR trade_date < '2016-01-01'").fetchone()[0] == 0
    assert set(r[0] for r in con.execute("SELECT DISTINCT instrument_type FROM stg.instruments").fetchall()) == {"IDO", "IDF"}
    e = entries["options_analytics"]
    assert e.staged_rows == e.source_rows_filtered == n_opt
    assert e.source_rows_total > n_opt  # RELIANCE and pre-2016 rows exist in the source
    assert "instrument_type" in e.columns and not e.columns_missing
    assert con.execute("SELECT count(*) FROM meta.extraction_manifest").fetchone()[0] == 7
    manifest_file = next(settings.path("manifests_dir").glob("extract_*.json"))
    assert len(json.loads(manifest_file.read_text())["tables"]) == 7
    # market data limited to staged instruments
    assert con.execute("SELECT count(*) FROM stg.market_data_daily WHERE instrument_key NOT IN (SELECT instrument_key FROM stg.instruments)").fetchone()[0] == 0


def test_extraction_is_deterministic(con, settings):
    _run(con, settings, tables=["instruments", "options_analytics"])
    a = con.execute("SELECT * FROM stg.options_analytics").fetchall()
    _run(con, settings, tables=["instruments", "options_analytics"])
    assert a == con.execute("SELECT * FROM stg.options_analytics").fetchall()


def test_group_selection(con, settings):
    _run(con, settings, groups=["primary"], tables=["instruments", "fo_volatility"])
    assert {r[0] for r in con.execute("SELECT DISTINCT ticker FROM stg.instruments").fetchall()} == {"NIFTY", "BANKNIFTY"}


def test_missing_required_column_is_actionable(con, settings):
    spec = ExtractSpec("instruments", ("instrument_key", "does_not_exist"), ("ticker",))
    with pytest.raises(ExtractionError, match="does_not_exist"):
        extract_table(con, settings, spec, "r1")


def test_unknown_table(con, settings):
    with pytest.raises(ExtractionError, match="Unknown table"):
        _run(con, settings, tables=["nope"])


def test_inspect_and_inventory(con, settings):
    rid = start_run(con, "t", settings.config_version)
    schema = inspect_schema(con, settings, rid)
    assert "options_analytics" in schema
    inv = source_inventory(con, settings, rid)
    assert inv["tables"]["options_analytics"]["rows"] > 0
    assert inv["blocks"]["options_analytics_by_ticker"]["rows"]
    assert con.execute("SELECT count(*) FROM meta.source_schema WHERE run_id=?", [rid]).fetchone()[0] > 0


def test_canonical_requires_staging(con, settings):
    with pytest.raises(CanonicalError, match="not staged"):
        build_canonical(con, settings)


def test_canonical_views(con, settings):
    _run(con, settings)
    build_canonical(con, settings)
    build_canonical(con, settings)  # rebuild must be idempotent
    assert con.execute("SELECT count(*) FROM canon.opt_eod").fetchone()[0] == 2 * 4 * 11 * 2 * 3
    assert con.execute("SELECT min(days_to_expiry) FROM canon.opt_eod WHERE trade_date='2024-01-03' AND expiry='2024-01-04'").fetchone()[0] == 1
    # futures price joined from market_data_daily
    assert con.execute("SELECT count(*) FROM canon.fut_eod WHERE close IS NOT NULL").fetchone()[0] == 2 * 2 * 3
    # ticker mapping for index levels
    assert con.execute("SELECT count(*) FROM canon.idx_eod WHERE ticker='NIFTY'").fetchone()[0] == 3
    me = dict(con.execute("SELECT expiry::VARCHAR, is_month_last_expiry FROM canon.monthly_expiries WHERE ticker='NIFTY'").fetchall())
    assert me == {"2024-01-04": False, "2024-01-11": False, "2024-01-25": True, "2024-02-29": True}
