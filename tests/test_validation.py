from embr.ingestion.extract import run_extraction
from embr.runs import start_run
from embr.validation.runner import export_audit_csv, run_validation


def _prepare(con, settings):
    rid = start_run(con, "test", settings.config_version)
    run_extraction(con, settings, rid)
    return rid


def test_full_validation_runs_clean(con, settings):
    rid = _prepare(con, settings)
    counts = run_validation(con, settings, rid)
    assert counts["FAIL"] == 0, con.execute("SELECT check_name, metric, detail FROM res.data_quality_audit WHERE status='FAIL'").fetchall()
    failed = con.execute("SELECT * FROM res.data_quality_audit WHERE metric='check_failed_to_run'").fetchall()
    assert not failed
    assert export_audit_csv(con, settings, rid).is_file()


def test_chain_coverage_counts(con, settings):
    rid = _prepare(con, settings)
    run_validation(con, settings, rid)
    row = con.execute("""SELECT n_otm_calls, n_otm_puts, n_strikes FROM res.chain_coverage
        WHERE ticker='NIFTY' AND trade_date='2024-01-02' AND expiry='2024-01-25' AND sample='price_eligible'""").fetchone()
    assert row == (5, 5, 11)  # strikes 21600..22000 are OTM calls, 21000..21400 OTM puts (spot 21500)


def test_settlement_semantics_flagged(con, settings):
    rid = _prepare(con, settings)
    run_validation(con, settings, rid)
    r = con.execute("""SELECT status FROM res.data_quality_audit
        WHERE check_name='settlement_price_semantics' AND ticker='NIFTY' AND metric LIKE 'share_settlement_near%'""").fetchone()
    assert r[0] == "WARN"


def test_duplicates_detected_and_reconciliation(con, settings):
    rid = _prepare(con, settings)
    con.execute("INSERT INTO stg.market_data_daily SELECT * FROM stg.market_data_daily WHERE instrument_key = 1 LIMIT 1")
    run_validation(con, settings, rid)
    dup = con.execute("SELECT status, value FROM res.data_quality_audit WHERE check_name='opt_duplicate_keys' AND ticker='NIFTY'").fetchone()
    assert dup == ("FAIL", 1.0)
    rec = con.execute("SELECT status FROM res.data_quality_audit WHERE check_name='staging_rowcount_reconciliation' "
                      "AND metric='stg.market_data_daily staged_rows_now_vs_manifest'").fetchone()
    assert rec[0] == "FAIL"


def test_aggregate_cross_check(con, settings):
    rid = _prepare(con, settings)
    run_validation(con, settings, rid)
    rows = dict(con.execute("SELECT metric, value FROM res.data_quality_audit WHERE check_name='opt_vs_options_analytics' AND ticker='NIFTY'").fetchall())
    assert rows["share_expiry_rows_found_in_opt_eod"] == 1.0 and rows["share_ce_oi_agree"] == 1.0 and rows["share_pe_oi_agree"] == 1.0


def test_futures_basis_plausible(con, settings):
    rid = _prepare(con, settings)
    run_validation(con, settings, rid)
    v = con.execute("SELECT value FROM res.data_quality_audit WHERE check_name='futures_vs_spot' AND ticker='NIFTY' "
                    "AND metric='annualised_basis_vs_spot_median'").fetchone()[0]
    assert abs(v - 0.08) < 1e-6
