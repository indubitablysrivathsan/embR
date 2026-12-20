"""End-to-end IV stage on the synthetic candL database (conftest.py)."""
import dataclasses

import pytest

from embr.ingestion.canonical import build_canonical
from embr.ingestion.extract import run_extraction
from embr.research.iv import IVSettings, IVStageError, preflight, run_iv
from embr.runs import start_run


@pytest.fixture()
def staged(con, settings):
    run_extraction(con, settings, start_run(con, "test", settings.config_version))
    build_canonical(con, settings)
    # Stand-ins for the pre-built normalised views that live in the real research DB.
    con.execute("CREATE OR REPLACE VIEW main.fut_eod_normalised AS SELECT *, expiry AS normalised_expiry FROM canon.fut_eod")
    con.execute("CREATE OR REPLACE VIEW main.opt_monthly_1m AS SELECT *, expiry AS normalised_expiry FROM canon.opt_eod")
    return con


def _frozen(settings):
    m = {**settings.methodology, "iv": {**settings.methodology["iv"], "iv_methodology_frozen": True}}
    return dataclasses.replace(settings, methodology=m)


def test_refuses_unfrozen_methodology(staged, settings):
    with pytest.raises(IVStageError, match="not frozen"):
        run_iv(staged, settings, "r-unfrozen")
    assert staged.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = 'iv_inputs'").fetchone()[0] == 0


def test_preflight_reports_missing_columns(staged, settings):
    staged.execute("CREATE OR REPLACE VIEW main.opt_monthly_1m AS SELECT ticker, trade_date FROM canon.opt_eod")
    with pytest.raises(IVStageError, match="lacks column"):
        preflight(staged, IVSettings.from_settings(settings))


def test_end_to_end(staged, settings):
    s = _frozen(settings)
    out = run_iv(staged, s, "run-1")
    assert out["frozen"] is True and out["output_rows"] > 0

    inputs = staged.execute("SELECT count(*) FROM res.iv_inputs").fetchone()[0]
    # NIFTY + BANKNIFTY only, 4 expiries, 3 dates, 2 types; strikes within 1% of 21500 are 21300..21700 (5 strikes)
    assert inputs == 2 * 4 * 3 * 2 * 5
    assert staged.execute("SELECT count(*) FROM res.iv_inputs WHERE ticker NOT IN ('NIFTY','BANKNIFTY')").fetchone()[0] == 0

    # three scenarios, every input row present in each, no NULL status
    per = dict(staged.execute("SELECT rate_scenario, count(*) FROM res.iv_contract_daily GROUP BY 1").fetchall())
    assert per == {"base": inputs, "low": inputs, "high": inputs}
    assert staged.execute("SELECT count(*) FROM res.iv_contract_daily WHERE solver_status IS NULL").fetchone()[0] == 0
    assert dict(staged.execute("SELECT rate_scenario, rate FROM res.iv_contract_daily GROUP BY 1, 2").fetchall()) == \
        {"base": 0.06, "low": 0.05, "high": 0.07}

    # exclusion reasons: expiries without futures are not matched; nothing is deleted
    reasons = {r[0] for r in staged.execute(
        "SELECT DISTINCT iv_exclusion_reason FROM res.iv_inputs WHERE NOT iv_eligible").fetchall()}
    assert "no_matching_futures" in reasons and "zero_volume" in reasons
    assert staged.execute("SELECT count(*) FROM res.iv_inputs WHERE iv_exclusion_reason = 'no_matching_futures' "
                          "AND normalised_expiry IN ('2024-01-04','2024-01-11') ").fetchone()[0] > 0

    # invariants: IV present iff status OK; ineligible rows are NOT_ELIGIBLE; both bounds statuses occur
    assert staged.execute("SELECT count(*) FROM res.iv_contract_daily WHERE (iv IS NOT NULL) <> (solver_status = 'OK')").fetchone()[0] == 0
    assert staged.execute("SELECT count(*) FROM res.iv_contract_daily WHERE NOT iv_eligible AND solver_status <> 'NOT_ELIGIBLE'").fetchone()[0] == 0
    statuses = {r[0] for r in staged.execute("SELECT DISTINCT solver_status FROM res.iv_contract_daily").fetchall()}
    assert {"OK", "NOT_ELIGIBLE", "BELOW_LOWER_BOUND"} <= statuses

    # solved rows reprice to the premium
    assert staged.execute("SELECT max(abs(price_residual)) FROM res.iv_contract_daily WHERE solver_status = 'OK'").fetchone()[0] < 1e-6
    # DTE is recomputed from the normalised expiry
    assert staged.execute("SELECT count(*) FROM res.iv_inputs WHERE dte_norm <> date_diff('day', trade_date, normalised_expiry)").fetchone()[0] == 0
    # band labels are separate and consistent with moneyness
    assert staged.execute("SELECT count(*) FROM res.iv_inputs WHERE (moneyness_band = 'primary' AND moneyness_abs > 0.005) "
                          "OR (moneyness_band = 'secondary' AND (moneyness_abs <= 0.005 OR moneyness_abs > 0.01))").fetchone()[0] == 0
    assert staged.execute("SELECT count(*) FROM res.iv_contract_daily_latest").fetchone()[0] == 3 * inputs


def test_rerun_appends_new_run_and_latest_view_follows(staged, settings):
    s = _frozen(settings)
    run_iv(staged, s, "20260101T000000Z-aaaa")
    run_iv(staged, s, "20260102T000000Z-bbbb")
    assert staged.execute("SELECT count(DISTINCT run_id) FROM res.iv_contract_daily").fetchone()[0] == 2
    assert staged.execute("SELECT DISTINCT run_id FROM res.iv_contract_daily_latest").fetchone()[0] == "20260102T000000Z-bbbb"


def test_duplicate_futures_rows_abort_instead_of_deduplicating(staged, settings):
    staged.execute("CREATE OR REPLACE VIEW main.fut_eod_normalised AS "
                   "SELECT *, expiry AS normalised_expiry FROM canon.fut_eod "
                   "UNION ALL SELECT *, expiry AS normalised_expiry FROM canon.fut_eod")
    with pytest.raises(IVStageError, match="duplicate"):
        run_iv(staged, _frozen(settings), "run-dup")


def test_unfrozen_run_is_stamped(staged, settings):
    run_iv(staged, settings, "run-exploratory", allow_unfrozen=True)
    assert staged.execute("SELECT DISTINCT methodology_frozen FROM res.iv_contract_daily").fetchall() == [(False,)]
