import csv
import dataclasses

import pytest

from embr.ingestion.canonical import build_canonical
from embr.ingestion.extract import run_extraction
from embr.research.iv import run_iv
from embr.research.iv_validation import IVValidationError, run_iv_validation
from embr.runs import start_run

EXPECTED_BLOCKS = {"reconciliation", "status_summary", "bound_violations", "rate_sensitivity", "iv_distribution",
                   "extreme_iv_by_dte", "extreme_iv_by_month", "temporal_continuity"}


@pytest.fixture()
def solved(con, settings):
    run_extraction(con, settings, start_run(con, "test", settings.config_version))
    build_canonical(con, settings)
    con.execute("CREATE OR REPLACE VIEW main.fut_eod_normalised AS SELECT *, expiry AS normalised_expiry FROM canon.fut_eod")
    con.execute("CREATE OR REPLACE VIEW main.opt_monthly_1m AS SELECT *, expiry AS normalised_expiry FROM canon.opt_eod")
    m = {**settings.methodology, "iv": {**settings.methodology["iv"], "iv_methodology_frozen": True}}
    s = dataclasses.replace(settings, methodology=m)
    run_iv(con, s, "20260101T000000Z-test")
    return con, s


def _read(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_validation_writes_every_block_and_reconciles(solved):
    con, settings = solved
    out = run_iv_validation(con, settings)
    assert out["iv_run_id"] == "20260101T000000Z-test" and set(out["rows"]) == EXPECTED_BLOCKS
    d = settings.path("audit_dir") / "iv_validation_20260101T000000Z-test"
    assert {p.stem for p in d.glob("*.csv")} == EXPECTED_BLOCKS
    rec = _read(d / "reconciliation.csv")
    total = con.execute("SELECT count(*) FROM res.iv_inputs").fetchone()[0]
    assert sum(int(r["n_candidates"]) for r in rec) == total
    assert sum(int(r["n_solved"]) for r in rec) == con.execute(
        "SELECT count(*) FROM res.iv_contract_daily WHERE rate_scenario='base' AND solver_status='OK'").fetchone()[0]
    sens = _read(d / "rate_sensitivity.csv")
    assert {r["rate_scenario"] for r in sens} == {"low", "high"}
    assert all(float(r["median_abs_diff_vol_pts"]) >= 0 for r in sens)
    bv = _read(d / "bound_violations.csv")
    assert bv and all(float(r["shortfall"]) < 0 for r in bv)


def test_missing_or_unknown_run_is_actionable(con, settings):
    with pytest.raises(IVValidationError, match="run scripts/run_research.py iv"):
        run_iv_validation(con, settings)


def test_unknown_run_id(solved):
    con, settings = solved
    with pytest.raises(IVValidationError, match="No rows"):
        run_iv_validation(con, settings, "nope")


def test_temporal_check_catches_one_day_jump_that_a_monthly_median_would_hide(tmp_path):
    """Regression for the v1 check: grouping by month averaged away single-session repricings."""
    import duckdb
    from embr.db import execute_block, load_blocks

    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA canon; CREATE SCHEMA res")
    con.execute("CREATE TABLE canon.idx_eod AS SELECT DATE '2019-05-01' + CAST(i AS INTEGER) AS trade_date FROM range(0, 20) t(i)")
    con.execute("""CREATE TABLE res.iv_contract_daily AS
        SELECT 'r' AS run_id, 'base' AS rate_scenario, 'OK' AS solver_status, 'NIFTY' AS ticker,
               CASE WHEN k % 2 = 0 THEN 'CE' ELSE 'PE' END AS option_type, k AS instrument_key,
               DATE '2019-05-01' + CAST(d AS INTEGER) AS trade_date,
               CASE WHEN d = 10 THEN 0.40 ELSE 0.15 END AS iv   -- one-session spike, back to normal next day
        FROM range(0, 12) a(k), range(0, 20) b(d)""")
    block = next(b for b in load_blocks("05_iv_validation/iv_checks.sql") if b.name == "temporal_continuity")
    params = {"iv_run_id": "r", "iv_val_max_session_gap": 5, "iv_val_jump_min_contracts": 5, "iv_val_jump_vol_pts": 10.0}
    rows = execute_block(con, block.sql, params).fetchall()
    dates = {(str(r[1]), r[2], r[6]) for r in rows}
    assert dates == {("2019-05-11", 1, 25.0), ("2019-05-12", 1, -25.0)}
