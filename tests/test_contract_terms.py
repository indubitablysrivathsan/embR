import csv
import datetime as dt
import hashlib
from dataclasses import replace

import duckdb
import pytest

from embr.config import load_settings
from embr.ingestion import contract_terms as ct
from embr.research import backtest_feasibility as bf

D1, D2 = dt.date(2024, 2, 6), dt.date(2024, 2, 7)


def make_source(path, lots=None):
    """Two NIFTY option strikes with DIFFERENT lot sizes on the same dates, a future, and a remapped BANKNIFTY expiry."""
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE instruments(instrument_key BIGINT, instrument_type VARCHAR, ticker VARCHAR, expiry DATE, strike DOUBLE, option_type VARCHAR)")
    con.execute("CREATE TABLE instrument_contract_daily(trade_date DATE, instrument_key BIGINT, lot_size INTEGER, min_lot INTEGER, margin_pct DOUBLE, "
                "settlement_method VARCHAR, exercise_style VARCHAR)")
    contracts = [(1, "IDO", "NIFTY", "2024-02-29", 22000, "CE"), (2, "IDO", "NIFTY", "2024-02-29", 22000, "PE"), (3, "IDF", "NIFTY", "2024-02-29", None, None),
                 (4, "IDO", "NIFTY", "2024-03-28", 22000, "CE"), (5, "IDO", "BANKNIFTY", "2024-03-28", 47000, "CE"), (6, "STO", "RELIANCE", "2024-02-29", 100, "CE")]
    con.executemany("INSERT INTO instruments VALUES (?,?,?,?,?,?)", [list(c) for c in contracts])
    values = {1: 50, 2: 50, 3: 50, 4: 25, 5: 15, 6: 250, **(lots or {})}
    con.executemany("INSERT INTO instrument_contract_daily VALUES (?,?,?,?,?,?,?)", [[d, k, v, v, 10.0, "Cash", "European"] for k, v in values.items() for d in (D1, D2)])
    con.close()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    make_source(tmp_path / "candl.duckdb")
    base = load_settings(env={})
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "contract_terms.yaml").write_text("x: 1")
    settings = replace(base, root=tmp_path, source_db_path=tmp_path / "candl.duckdb", research_db_path=tmp_path / "research.duckdb")
    cfg = dict(ct.load_config(base), expected_timeline={"NIFTY": [["2024-02-06", [25, 50]]], "BANKNIFTY": [["2024-02-06", [15]]]})
    monkeypatch.setattr(ct, "load_config", lambda _: cfg)
    con = duckdb.connect(str(settings.research_db_path))
    con.execute('CREATE SCHEMA stg; CREATE SCHEMA "ref"')
    con.execute("CREATE TABLE \"ref\".expiry_date_map AS SELECT 'BANKNIFTY' AS ticker, DATE '2024-03-28' AS raw_expiry, DATE '2024-03-27' AS normalised_expiry")
    yield con, settings, cfg, tmp_path
    con.close()


def read(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def digest(path):
    return hashlib.md5(path.read_bytes()).hexdigest()


def test_import_is_exact_idempotent_and_leaves_source_unchanged(env):
    con, s, _, tmp = env
    before = digest(s.source_db_path)
    first = ct.run(con, s)
    assert (first["inserted"], first["stored_after"]) == (10, 10)                    # the STO contract is out of scope
    second = ct.run(con, s)
    assert (second["inserted"], second["stored_after"]) == (0, 10)
    assert digest(s.source_db_path) == before
    assert con.execute("SELECT DISTINCT raw_expiry, normalised_expiry FROM stg.contract_terms WHERE ticker = 'BANKNIFTY'").fetchall() == \
        [(dt.date(2024, 3, 28), dt.date(2024, 3, 27))]
    out = tmp / "research" / "audit" / "contract_terms"
    assert all(r["n_violations"] == "0" for r in read(out / "CT08_checks.csv"))
    history = [r for r in read(out / "CT02_lot_size_history.csv") if r["ticker"] == "NIFTY" and r["instrument_type"] == "ALL"]
    assert [(r["new_lot_sizes"], r["event"]) for r in history] == [("[25, 50]", "INITIAL")]


def test_conflicting_respecification_aborts_without_overwriting(env):
    con, s, _, tmp = env
    ct.run(con, s)
    con.execute("DETACH src")
    s.source_db_path.unlink()
    make_source(s.source_db_path, lots={1: 75})
    with pytest.raises(ct.ContractTermsError, match="differ from the source"):
        ct.run(con, s)
    assert con.execute("SELECT DISTINCT lot_size FROM stg.contract_terms WHERE source_instrument_key = 1").fetchall() == [(50,)]
    assert not (tmp / "research" / "audit" / "contract_terms" / "manifest.json").exists()


@pytest.mark.parametrize("defect", ["duplicate_key", "wrong_timeline"])
def test_bad_source_or_failed_check_imports_nothing(env, defect):
    con, s, cfg, _ = env
    if defect == "duplicate_key":
        c = duckdb.connect(str(s.source_db_path))
        c.execute("INSERT INTO instrument_contract_daily SELECT * FROM instrument_contract_daily WHERE instrument_key = 1")
        c.close()
    else:
        cfg["expected_timeline"]["NIFTY"] = [["2024-02-06", [50]]]
    with pytest.raises(ct.ContractTermsError):
        ct.run(con, s)
    assert not con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = 'contract_terms'").fetchone()[0]


def test_resolution_is_exact_per_leg_and_date(env):
    con, s, *_ = env
    ct.run(con, s)
    days = [D1, D2]
    ok = bf.resolve_terms(con, dict(call=1, put=2, future=3), days)
    assert (ok["terms_status"], ok["option_lot_sizes"], ok["futures_lot_sizes"]) == ("complete", "50", "50")
    other = bf.resolve_terms(con, dict(call=4, put=4, future=3), days)                # option and futures lots differ: flagged, both kept
    assert (other["terms_status"], other["option_lot_sizes"], other["futures_option_lot_differs_days"]) == ("complete", "25", 2)
    assert bf.resolve_terms(con, dict(call=1, put=4, future=3), days)["terms_status"] == "call_put_mismatch"
    gap = bf.resolve_terms(con, dict(call=1, put=2, future=3), [dt.date(2024, 2, 5), *days])
    assert (gap["terms_status"], gap["term_days_missing"]) == ("missing", 1)          # nothing is filled backwards or forwards
    assert bf.resolve_terms(con, dict(call=1, put=None, future=3), days)["terms_status"] == "missing"
    con.execute("UPDATE stg.contract_terms SET lot_size = NULL WHERE source_instrument_key = 3 AND trade_date = ?", [D2])
    assert bf.resolve_terms(con, dict(call=1, put=2, future=3), days)["term_days_missing"] == 1
    con.execute("INSERT INTO stg.contract_terms SELECT * FROM stg.contract_terms WHERE source_instrument_key = 1")
    assert bf.resolve_terms(con, dict(call=1, put=2, future=3), days)["terms_status"] == "conflicting"


def test_verdicts_are_separate_and_partial_terms_do_not_pass():
    record = dict(ticker="NIFTY", expiry="2024-02-29", entry_date="2024-02-08", first_failed_stage=None, terms_status="missing", staged_table_had_lot=True)
    full = dict(record, terms_status="complete")
    ref = dict(settlement_and_specification_history="cited", historical_fee_schedule=None, slippage_model=None, historical_margin=None)
    v = bf.verdict([record, full], {}, dict(reference_data=ref))
    assert (v["price_complete_paths"], v["passing_paths"]) == (2, 1)
    assert (v["gross_feasibility"], v["net_feasibility"], v["capital_feasibility"], v["pnl_permitted"]) == ("READY_FOR_HUMAN_REVIEW", "BLOCKED", "BLOCKED", False)
    tables = bf.coverage_tables([record, full], "2024-02-06")
    assert tables["BF06_remaining_missing_terms"][1] == [["NIFTY", "2024", "missing", "within_source_period", 1]]
