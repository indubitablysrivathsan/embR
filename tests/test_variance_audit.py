"""Variance-strip feasibility audit on a crafted market whose answers are known in advance.

Calendar: weekdays 2023-11-27..2024-03-28 minus four holidays (2023-12-25, 2024-01-26, 2024-03-08, 2024-03-25) plus one
Saturday session (2024-01-20). Monthly expiries (Thursdays): Nov30, Dec28, Jan25, Feb29, Mar28. NIFTY forward 21500, strikes
21000..22000 step 100, close = intrinsic + 30, volume 100. Injected defects are listed in _DEFECTS and asserted individually.
"""
import csv
import dataclasses
import datetime as dt
import math

import duckdb
import pytest

from embr.research import variance_audit as va

D = dt.date
HOLIDAYS = {D(2023, 12, 25), D(2024, 1, 26), D(2024, 3, 8), D(2024, 3, 25)}
SATURDAY = D(2024, 1, 20)
MONTHLY = [D(2023, 11, 30), D(2023, 12, 28), D(2024, 1, 25), D(2024, 2, 29), D(2024, 3, 28)]
PREV = {D(2023, 11, 30): D(2023, 10, 26), D(2023, 12, 28): D(2023, 11, 30), D(2024, 1, 25): D(2023, 12, 28),
        D(2024, 2, 29): D(2024, 1, 25), D(2024, 3, 28): D(2024, 2, 29)}
RATE, SPY = 0.06, 252


def _sessions():
    out, d = [], D(2023, 11, 27)
    while d <= D(2024, 3, 28):
        if d.weekday() < 5 and d not in HOLIDAYS:
            out.append(d)
        d += dt.timedelta(days=1)
    return sorted(out + [SATURDAY])


SESS = _sessions()
IDX = {d: i for i, d in enumerate(SESS)}


def dte(trade_date, expiry):
    return IDX[expiry] - IDX[trade_date]


def make_db(last_observed=None, bank_all=False, apr=False):
    """last_observed: market data ends here (later expiries are listed but unobserved). apr: add a later monthly contract (the 'December' analogue)."""
    sess = [d for d in SESS if last_observed is None or d <= last_observed]
    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA canon; CREATE SCHEMA ref; CREATE SCHEMA res")
    con.execute("CREATE TABLE cal(trade_date DATE)")
    con.executemany("INSERT INTO cal VALUES (?)", [(d,) for d in sess])
    con.execute("CREATE TABLE tk AS SELECT ticker, CAST(f AS DOUBLE) AS f, CAST(k0 AS DOUBLE) AS k0 FROM (VALUES ('NIFTY', 21500.0, 21000.0), "
                "('BANKNIFTY', 48500.0, 48000.0), ('FINNIFTY', 19000.0, 18500.0)) t(ticker, f, k0)")
    con.execute("""CREATE TABLE ex AS SELECT * FROM (VALUES
        ('NIFTY', DATE '2023-12-28'), ('NIFTY', DATE '2024-01-25'), ('NIFTY', DATE '2024-02-29'), ('NIFTY', DATE '2024-03-28'),
        ('NIFTY', DATE '2024-01-04'),                      -- weekly: must never enter the monthly windows
        ('BANKNIFTY', DATE '2024-01-25'), ('FINNIFTY', DATE '2024-01-25')) t(ticker, expiry)""")
    if bank_all:
        con.execute("INSERT INTO ex VALUES ('BANKNIFTY', DATE '2023-12-28'), ('BANKNIFTY', DATE '2024-02-29'), ('BANKNIFTY', DATE '2024-03-28')")
    if apr:
        con.execute("INSERT INTO ex VALUES ('NIFTY', DATE '2024-04-25')" + (", ('BANKNIFTY', DATE '2024-04-25')" if bank_all else ""))
    con.execute("CREATE TABLE ref.expiry_date_map AS SELECT * FROM (VALUES ('NIFTY', DATE '2023-06-29', DATE '2023-06-28', 'holiday adjustment')) t(ticker, raw_expiry, normalised_expiry, reason)")
    con.execute("""CREATE TABLE main.opt_eod_normalised AS
        SELECT k.ticker, c.trade_date, e.expiry, e.expiry AS normalised_expiry,
               k.ticker || '|' || strftime(e.expiry, '%Y%m%d') || '|' || CAST(CAST(k.k0 + 100 * s.i AS INTEGER) AS VARCHAR) || '|' || ty.t AS instrument_key,
               k.k0 + 100 * s.i AS strike, ty.t AS option_type,
               greatest(CASE WHEN ty.t = 'CE' THEN k.f - (k.k0 + 100 * s.i) ELSE (k.k0 + 100 * s.i) - k.f END, 0) + 30 AS close,
               greatest(CASE WHEN ty.t = 'CE' THEN k.f - (k.k0 + 100 * s.i) ELSE (k.k0 + 100 * s.i) - k.f END, 0) + 30 AS last,
               greatest(CASE WHEN ty.t = 'CE' THEN k.f - (k.k0 + 100 * s.i) ELSE (k.k0 + 100 * s.i) - k.f END, 0) + 30 AS settlement_price,
               100 AS volume, CAST(NULL AS BIGINT) AS trade_count, 1000 AS open_interest
        FROM tk k JOIN ex e ON e.ticker = k.ticker CROSS JOIN cal c CROSS JOIN range(0, 11) s(i) CROSS JOIN (VALUES ('CE'), ('PE')) ty(t)
        WHERE c.trade_date <= e.expiry""")
    con.execute("""CREATE TABLE main.fut_eod_normalised AS
        SELECT k.ticker, c.trade_date, e.expiry AS normalised_expiry, k.ticker || 'FUT' || strftime(e.expiry, '%Y%m%d') AS instrument_key, k.f AS close
        FROM tk k JOIN ex e ON e.ticker = k.ticker CROSS JOIN cal c WHERE c.trade_date <= e.expiry""")
    con.execute("CREATE TABLE canon.idx_eod AS SELECT k.ticker, c.trade_date, k.f AS close FROM tk k CROSS JOIN cal c")
    con.execute("CREATE TABLE canon.fut_eod AS SELECT ticker, trade_date FROM main.fut_eod_normalised")
    con.execute("""CREATE TABLE main.monthly_expiry_windows AS
        SELECT k.ticker, m.cur AS current_expiry, m.prev AS previous_expiry FROM tk k CROSS JOIN (VALUES
        (DATE '2023-11-30', DATE '2023-10-26'), (DATE '2023-12-28', DATE '2023-11-30'), (DATE '2024-01-25', DATE '2023-12-28'),
        (DATE '2024-02-29', DATE '2024-01-25'), (DATE '2024-03-28', DATE '2024-02-29') ) m(cur, prev)""")
    if apr:
        con.execute("INSERT INTO main.monthly_expiry_windows SELECT ticker, DATE '2024-04-25', DATE '2024-03-28' FROM tk")
    # existing window-1 view, same logic as the research DB definition
    con.execute("""CREATE VIEW main.opt_monthly_1m AS
        SELECT o.*, w.previous_expiry AS window_start_expiry, w.current_expiry AS window_end_expiry
        FROM main.opt_eod_normalised o JOIN main.monthly_expiry_windows w ON o.ticker = w.ticker AND o.normalised_expiry = w.current_expiry
        WHERE w.previous_expiry IS NOT NULL AND o.trade_date > w.previous_expiry AND o.trade_date <= w.current_expiry""")
    # ---- injected defects (NIFTY, expiry 2024-02-29 unless stated) ----
    q = "ticker = 'NIFTY' AND expiry = DATE '{e}' AND trade_date = DATE '{d}'"
    con.execute(f"DELETE FROM main.opt_eod_normalised WHERE {q.format(e='2024-02-29', d='2024-02-05')} AND strike = 21300")            # missing strike
    con.execute(f"DELETE FROM main.opt_eod_normalised WHERE {q.format(e='2024-02-29', d='2024-02-06')} AND strike = 21400 AND option_type = 'PE'")  # missing put
    con.execute(f"UPDATE main.opt_eod_normalised SET close = 1.0 WHERE {q.format(e='2024-02-29', d='2024-02-01')} AND strike = 21000 AND option_type = 'CE'")  # lower-bound violation
    con.execute(f"UPDATE main.opt_eod_normalised SET close = 44000.0 WHERE {q.format(e='2024-02-29', d='2024-02-01')} AND strike = 22000 AND option_type = 'PE'")  # upper-bound violation
    con.execute(f"UPDATE main.opt_eod_normalised SET close = NULL WHERE {q.format(e='2024-01-25', d='2024-01-03')} AND strike = 21800 AND option_type = 'CE'")    # null premium
    con.execute(f"UPDATE main.opt_eod_normalised SET close = 0.0 WHERE {q.format(e='2024-01-25', d='2024-01-03')} AND strike = 21900 AND option_type = 'CE'")     # zero premium
    con.execute(f"UPDATE main.opt_eod_normalised SET volume = 0 WHERE {q.format(e='2024-01-25', d='2024-01-05')} AND strike = 21200 AND option_type = 'CE'")     # unchanged close, zero volume
    con.execute("DELETE FROM main.opt_eod_normalised WHERE ticker = 'NIFTY' AND expiry = DATE '2024-02-29' AND trade_date = DATE '2024-02-12'")             # whole date missing
    con.execute("DELETE FROM main.fut_eod_normalised WHERE ticker = 'NIFTY' AND normalised_expiry = DATE '2024-03-28' AND trade_date = DATE '2024-03-27'")  # no forward
    return con


@pytest.fixture(scope="module")
def audited(tmp_path_factory):
    from embr.config import load_settings
    root = tmp_path_factory.mktemp("va_root")
    import shutil
    from embr.config import PROJECT_ROOT
    shutil.copytree(PROJECT_ROOT / "config", root / "config")
    settings = all_history(load_settings(root, env={}))
    con = make_db()
    result = va.run_variance_audit(con, settings, "test-run")
    out = {}
    for f in (root / "research/audit/variance_feasibility_test-run").glob("*.csv"):
        with open(f, newline="", encoding="utf-8") as fh:
            out[f.stem] = list(csv.DictReader(fh))
    return con, settings, result, out


def expected_chains():
    """(ticker, win, trade_date, expiry) chains the audit must produce, derived independently from the dates above."""
    chains = set()
    spec = {"NIFTY": MONTHLY[1:], "BANKNIFTY": [D(2024, 1, 25)]}
    for t, exps in spec.items():
        for e in exps:
            cur = [d for d in SESS if PREV[e] < d <= e]
            nxt = [d for d in SESS if PREV[PREV[e]] < d <= PREV[e]]
            for d in cur:
                chains.add((t, "current", d, e))
            for d in nxt:
                chains.add((t, "next", d, e))
    chains.discard(("NIFTY", "current", D(2024, 2, 12), D(2024, 2, 29)))  # deleted date
    return chains


def with_cfg(settings, **over):
    return dataclasses.replace(settings, variance_audit={**settings.variance_audit, **over})


def all_history(settings):
    return with_cfg(settings, va_pair_current_expiry=None, va_pair_next_expiry=None)


def f(x):
    return float(x) if x not in ("", None) else None


def test_window_assignment_scope_and_no_duplicates(audited):
    con, *_ = audited
    got = {(t, w, d, e) for t, w, d, e in con.execute("SELECT DISTINCT ticker, win, trade_date, normalised_expiry FROM res.va_obs").fetchall()}
    assert got == expected_chains()
    assert {r[0] for r in con.execute("SELECT DISTINCT ticker FROM res.va_obs").fetchall()} == {"NIFTY", "BANKNIFTY"}  # FINNIFTY out of scope
    assert D(2024, 1, 4) not in {e for *_, e in got}                                                                       # weekly excluded
    # windows are disjoint per contract
    assert con.execute("SELECT count(*) - count(DISTINCT (instrument_key, trade_date)) FROM res.va_obs").fetchone()[0] == 0
    # 'next' window rows observe the contract before the current monthly expiry; its near_expiry is that monthly expiry
    assert con.execute("SELECT count(*) FROM res.va_obs WHERE win = 'next' AND NOT (trade_date <= near_expiry AND near_expiry < normalised_expiry)").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM res.va_obs WHERE win = 'current' AND near_expiry <> normalised_expiry").fetchone()[0] == 0


def test_duplicate_input_aborts(tmp_path):
    from embr.config import PROJECT_ROOT, load_settings
    import shutil
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config")
    settings = all_history(load_settings(tmp_path, env={}))
    con = make_db()
    con.execute("INSERT INTO main.fut_eod_normalised SELECT * FROM main.fut_eod_normalised WHERE ticker = 'NIFTY' AND trade_date = DATE '2024-01-03' "
                "AND normalised_expiry = DATE '2024-01-25'")
    with pytest.raises(va.VarianceAuditError, match="duplicate"):
        va.run_variance_audit(con, settings, "dup-run")


def test_trading_session_dte_weekends_holidays_and_expiry_day(audited):
    con, _, _, out = audited
    for d, e, n in con.execute("SELECT DISTINCT trade_date, normalised_expiry, dte_sessions FROM res.va_obs").fetchall():
        assert n == dte(d, e), (d, e, n)
    got = {(d, e): n for d, e, n in con.execute("SELECT DISTINCT trade_date, normalised_expiry, dte_sessions FROM res.va_obs").fetchall()}
    assert got[(D(2024, 1, 25), D(2024, 1, 25))] == 0                       # expiry day = 0
    assert got[(D(2024, 1, 24), D(2024, 1, 25))] == 1
    assert got[(D(2024, 1, 19), D(2024, 1, 25))] == 5                       # Saturday session 20th is counted
    assert got[(D(2024, 3, 22), D(2024, 3, 28))] == 3                       # Holi 25th is skipped
    assert got[(D(2024, 3, 7), D(2024, 3, 28))] == 13                       # Mar 8 and Mar 25 are holidays: 11-15, 18-22, 26-28
    # every DTE integrity check passes
    checks = {r["check_name"]: r for r in out["A_dte_validation"]}
    assert all(int(r["n_violations"]) == 0 for r in checks.values() if r["check_type"] == "hard"), checks
    assert checks["sessions_per_calendar_day_above_0.4"]["check_type"] == "diagnostic"   # evidence only, never a failure
    assert int(checks["expiry_day_dte_is_zero"]["n_checked"]) > 0


def test_calendar_validation(audited):
    con, settings, _, out = audited
    assert [r["trade_date"] for r in out["A_calendar_weekend_sessions"]] == ["2024-01-20"]
    gaps = {r["missing_weekday"]: r["fixed_date_holiday"] for r in out["A_calendar_weekday_gaps"]}
    assert gaps == {"2023-12-25": "True", "2024-01-26": "True", "2024-03-08": "False", "2024-03-25": "False"}
    cfg = {**settings.variance_audit, "va_known_holidays": ["2024-01-26", "2024-03-25"], "va_known_sessions": ["2024-01-20"]}
    ok = dataclasses.replace(settings, variance_audit=cfg)
    views = va.view_variables(ok)
    d, _ = va.run_checks(con, ok, views, "cal-ok")
    rows = {r["check_name"]: r for r in csv.DictReader(open(d / "A_calendar_known_checks.csv", newline=""))}
    assert all(r["passed"] == "True" for r in rows.values()), rows
    bad = dataclasses.replace(settings, variance_audit={**cfg, "va_known_holidays": ["2024-01-22"], "va_known_sessions": ["2024-01-26"]})
    d, _ = va.run_checks(con, bad, views, "cal-bad")
    rows = {r["check_name"]: r for r in csv.DictReader(open(d / "A_calendar_known_checks.csv", newline=""))}
    assert rows["known_holiday_is_not_a_session"]["passed"] == "False" and "2024-01-22" in rows["known_holiday_is_not_a_session"]["detail"]
    assert rows["known_session_is_in_calendar"]["passed"] == "False" and "2024-01-26" in rows["known_session_is_in_calendar"]["detail"]


def test_otm_classification_against_forward(audited):
    con, *_ = audited
    rows = con.execute("SELECT strike, option_type, side FROM res.va_obs WHERE ticker = 'NIFTY' AND win = 'current' "
                       "AND trade_date = DATE '2024-01-03' AND normalised_expiry = DATE '2024-01-25'").fetchall()
    assert len(rows) == 22
    for k, t, side in rows:
        exp = "atm" if k == 21500 else ("otm_put" if (t == "PE" and k < 21500) else "otm_call" if (t == "CE" and k > 21500)
                                         else "itm_put" if t == "PE" else "itm_call")
        assert side == exp, (k, t, side)
    assert {s for (s,) in con.execute("SELECT DISTINCT side FROM res.va_obs WHERE F IS NULL").fetchall()} == {"unknown"}


def test_call_put_pairing_and_parity(audited):
    con, _, _, out = audited
    chains = expected_chains()
    n_f = len([c for c in chains if c[0] == "NIFTY"]) - 1          # minus the chain without a forward (2024-03-27)
    nifty_pairs = sum(int(r["n_pairs"]) for r in out["F_parity_summary"] if r["ticker"] == "NIFTY")
    assert nifty_pairs == 11 * n_f - 4                                # 21300 deleted, 21400 put deleted, 21800 null, 21900 zero
    bank_pairs = sum(int(r["n_pairs"]) for r in out["F_parity_summary"] if r["ticker"] == "BANKNIFTY")
    assert bank_pairs == 11 * len([c for c in chains if c[0] == "BANKNIFTY"])   # independent of NIFTY defects
    d = dte(D(2024, 2, 1), D(2024, 2, 29))
    df = math.exp(-RATE * d / SPY)
    r_call = 10000 * abs((1.0 - 30.0) - df * 500) / 21500      # K=21000 call close forced to 1
    r_put = 10000 * abs((30.0 - 44000.0) - df * (21500 - 22000)) / 21500
    worst = max(f(r["abs_max_bps"]) for r in out["F_parity_summary"] if r["ticker"] == "NIFTY")
    assert worst == pytest.approx(max(r_call, r_put), rel=1e-9)
    # an undisturbed pair is only discounting residual: (F-K)(1-df)
    clean = [f(r["abs_median_bps"]) for r in out["F_parity_summary"] if r["ticker"] == "BANKNIFTY" and r["expiry_window"] == "current"]
    assert max(clean) < 5.0
    sens = {(r["ticker"], r["expiry_window"], r["rate"]): f(r["abs_median_bps"]) for r in out["F_parity_rate_sensitivity"]}
    assert len({k[2] for k in sens}) == 4


def test_theoretical_bounds(audited):
    con, _, _, out = audited
    for rate in ("0.0", "0.06"):
        rows = [r for r in out["E_bounds_summary"] if r["ticker"] == "NIFTY" and f(r["rate"]) == float(rate)]
        assert sum(int(r["n_lower_violations"]) for r in rows) == 1
        assert sum(int(r["n_upper_violations"]) for r in rows) == 1
        assert sum(int(r["n_checked"]) for r in rows) == sum(int(r["n_valid"]) for r in rows) + 2
        assert not [r for r in out["E_bounds_summary"] if r["ticker"] == "BANKNIFTY" and f(r["rate"]) == float(rate) and
                    (int(r["n_lower_violations"]) or int(r["n_upper_violations"]))]
    d = dte(D(2024, 2, 1), D(2024, 2, 29))
    df = math.exp(-RATE * d / SPY)
    mags = {r["violation_type"]: r for r in out["E_bounds_magnitude"] if r["ticker"] == "NIFTY"}
    assert f(mags["lower"]["points_max"]) == pytest.approx(df * 500 - 1.0, rel=1e-12)
    assert f(mags["upper"]["points_max"]) == pytest.approx(44000.0 - df * 22000, rel=1e-12)
    assert int(mags["lower"]["n_over_5_ticks"]) == 1
    worst = [r for r in out["E_bounds_worst"] if r["ticker"] == "NIFTY"]
    assert len(worst) == 2 and worst[0]["violation_type"] == "upper"      # larger magnitude first


def test_missing_strike_and_missing_type_detection(audited):
    _, _, _, out = audited
    nifty_cur = [r for r in out["C_missing_strikes"] if r["ticker"] == "NIFTY" and r["expiry_window"] == "current"]
    assert sum(int(r["n_missing_strikes"]) for r in nifty_cur) == 1
    assert sum(int(r["n_missing_put"]) for r in nifty_cur) == 1
    assert sum(int(r["n_missing_call"]) for r in nifty_cur) == 0
    others = [r for r in out["C_missing_strikes"] if not (r["ticker"] == "NIFTY" and r["expiry_window"] == "current")]
    assert sum(int(r["n_missing_strikes"]) + int(r["n_missing_put"]) + int(r["n_missing_call"]) for r in others) == 0


def test_missing_dates_forward_matching_and_price_quality(audited):
    _, _, _, out = audited
    miss = out["A_missing_expiry_observations"]
    assert [(r["ticker"], r["expiry_window"], r["normalised_expiry"], r["n_sessions_without_options"]) for r in miss] == [("NIFTY", "current", "2024-02-29", "1")]
    exc = out["A_forward_match_exceptions"]
    assert [(r["ticker"], r["expiry_window"], r["normalised_expiry"], r["n_without_forward"]) for r in exc] == [("NIFTY", "current", "2024-03-28", "22")]
    val = [r for r in out["D_price_validity"] if r["ticker"] == "NIFTY" and f(r["volume_threshold"]) == 0]
    assert sum(int(r["n_close_null"]) for r in val) == 1 and sum(int(r["n_close_non_positive"]) for r in val) == 1
    stale = [r for r in out["D_stale_evidence"] if r["ticker"] == "NIFTY"]
    assert sum(int(r["n_unchanged_zero_volume"]) for r in stale) == 1
    assert sum(int(r["n_unchanged_with_volume"]) for r in stale) > 0
    assert all(f(r["unchanged_share"]) is None or f(r["unchanged_share"]) <= 1 for r in stale)


def test_integration_feasibility_strip(audited):
    con, _, _, out = audited
    key = "ticker = 'NIFTY' AND win = 'current' AND trade_date = DATE '2024-01-03' AND normalised_expiry = DATE '2024-01-25'"
    r0 = con.execute(f"SELECT n_otm_puts, n_otm_calls, n_atm, min_put_strike, max_call_strike, max_gap_pct, put_range_sd, call_range_sd "
                     f"FROM res.va_chain_liq WHERE {key} AND min_volume = 0").fetchone()
    assert r0[:5] == (5, 3, 1, 21000.0, 22000.0)                          # calls 21800 (NULL) and 21900 (0) are not priced
    assert r0[5] == pytest.approx(300 / 21500)                            # strip 21000..21700 then 22000
    s = 60 / (math.sqrt(2 / math.pi) * 21500)
    assert r0[6] == pytest.approx(math.log(21500 / 21000) / s) and r0[7] == pytest.approx(math.log(22000 / 21500) / s)
    r_hi = con.execute(f"SELECT n_otm_puts, n_otm_calls, min_put_strike, max_gap_pct FROM res.va_chain_liq WHERE {key} AND min_volume = 1000").fetchone()
    assert r_hi == (0, 0, None, None)                                     # volume 100 < 1000: nothing qualifies, nothing invented
    assert con.execute(f"SELECT n_otm_puts FROM res.va_chain_liq WHERE {key} AND min_volume = 100").fetchone()[0] == 5
    assert con.execute("SELECT count(*) FROM res.va_chain_liq WHERE ticker = 'NIFTY' AND win = 'current' AND normalised_expiry = DATE '2024-03-28' "
                       "AND trade_date = DATE '2024-03-27'").fetchone()[0] == 0    # no forward -> excluded, reported in A_forward_match_exceptions
    cover = [r for r in out["G_band_coverage"] if f(r["volume_threshold"]) == 0]
    # NIFTY strikes span +/-2.33% of the forward, BANKNIFTY only +/-1.03%: coverage must differ by ticker and never be pooled
    for t, reaches in (("NIFTY", 0.02), ("BANKNIFTY", 0.01)):
        rows = [r for r in cover if r["ticker"] == t]
        assert all(f(r["share_covering"]) == 1.0 for r in rows if f(r["band"]) <= reaches), t
        assert all(f(r["share_covering"]) == 0.0 for r in rows if f(r["band"]) > reaches), t
    assert all(f(r["share_covering"]) == 0.0 for r in out["G_band_coverage"] if f(r["volume_threshold"]) == 1000)
    assert {r["volume_threshold"] for r in out["G_strike_counts"]} == {"0", "1", "10", "100", "1000"}


def test_every_block_written_with_identifiers_and_index(audited):
    _, settings, result, out = audited
    assert result["blocks"] == len(out) - 1 == 47 and "index" in out
    for name in ("A_window_summary", "B_chain_strike_counts", "C_otm_availability", "D_volume_distribution", "E_bounds_summary",
                 "F_parity_summary", "G_strike_counts"):
        assert out[name], name
        cols = out[name][0].keys()
        assert "ticker" in cols and any(c in cols for c in ("expiry_window",)), name
    assert {r["ticker"] for r in out["A_dte_distribution"]} == {"NIFTY", "BANKNIFTY"}
    assert {r["expiry_window"] for r in out["A_dte_distribution"]} == {"current", "next"}


def test_deterministic_outputs(audited, tmp_path):
    """A second full run on identical data yields byte-identical CSVs."""
    from embr.config import PROJECT_ROOT, load_settings
    import shutil
    _, settings, _, _ = audited
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config")
    s2 = all_history(load_settings(tmp_path, env={}))
    va.run_variance_audit(make_db(), s2, "test-run")
    a, b = settings.root / "research/audit/variance_feasibility_test-run", tmp_path / "research/audit/variance_feasibility_test-run"
    for f_ in sorted(a.glob("*.csv")):
        assert f_.read_bytes() == (b / f_.name).read_bytes(), f_.name


def test_variance_config_is_separate_from_the_archived_methodology_file(audited):
    """methodology.yaml is hashed into the IV v1.0.0 baseline: audit settings must live elsewhere and not collide with it."""
    _, settings, _, _ = audited
    assert settings.variance_audit and "variance_audit" not in settings.methodology
    assert not any(k.startswith("va_") for k in settings.methodology.get("iv", {}))
    params = settings.sql_params(["primary"])
    assert params["va_sessions_per_year"] == 252 and params["iv_rate_base"] == 0.06     # both sources visible to SQL, no collision
    assert (settings.root / "config" / "variance_audit.yaml").is_file()


# ============================== maturity pair, data ending before the expiries ==============================
LAST = D(2024, 3, 14)                      # market data ends here; the Mar 28 expiry and an Apr 25 contract are listed but unobserved
PAIR_C, PAIR_N, LATER = D(2024, 2, 29), D(2024, 3, 28), D(2024, 4, 25)
SCHED = [D(2024, 3, 15), D(2024, 3, 18), D(2024, 3, 19), D(2024, 3, 20), D(2024, 3, 21), D(2024, 3, 22), D(2024, 3, 26), D(2024, 3, 27), D(2024, 3, 28)]


def pair_settings(tmp_path, **over):
    import shutil
    from embr.config import PROJECT_ROOT, load_settings
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config", dirs_exist_ok=True)
    cfg = dict(va_pair_current_expiry="2024-02-29", va_pair_next_expiry="2024-03-28",
               va_scheduled_holidays=["2024-03-25"], va_scheduled_special_sessions=[])
    cfg.update(over)
    return with_cfg(load_settings(tmp_path, env={}), **cfg)


def read_dir(root, run):
    out = {}
    for fp in (root / f"research/audit/variance_feasibility_{run}").glob("*.csv"):
        with open(fp, newline="", encoding="utf-8") as fh:
            out[fp.stem] = list(csv.DictReader(fh))
    return out


def expected_pair_chains():
    chains = set()
    for t in ("NIFTY", "BANKNIFTY"):
        for d in (x for x in SESS if x <= LAST):
            if PREV[PAIR_C] < d <= PAIR_C:
                chains.add((t, "current", d, PAIR_C))        # current maturity
                chains.add((t, "next", d, PAIR_N))           # next maturity during the current cycle
            if PAIR_C < d <= PAIR_N:
                chains.add((t, "current", d, PAIR_N))        # the retained 'November' dates: next maturity in its own cycle
    chains.discard(("NIFTY", "current", D(2024, 2, 12), PAIR_C))   # make_db deletes this whole date (injected defect)
    return chains


@pytest.fixture()
def pair_run(tmp_path):
    settings = pair_settings(tmp_path)
    con = make_db(last_observed=LAST, bank_all=True, apr=True)
    result = va.run_variance_audit(con, settings, "pair-run")
    return con, settings, result, read_dir(tmp_path, "pair-run")


def test_future_expiries_get_scheduled_sessions_only_after_last_observed_date(pair_run):
    con, _, _, out = pair_run
    cal = con.execute("SELECT trade_date, session_source FROM res.va_calendar ORDER BY trade_date").fetchall()
    sched = [d for d, src in cal if src != "observed"]
    assert sched == SCHED and all(d > LAST for d in sched)                    # nothing invented inside the observed range
    assert [d for d, src in cal if src == "observed"] == [d for d in SESS if d <= LAST]
    assert {src for d, src in cal if d in SCHED} == {"scheduled_weekday"}
    assert D(2024, 3, 25) not in [d for d, _ in cal]                           # declared holiday is not generated
    assert [r["trade_date"] for r in out["A_calendar_scheduled_sessions"]] == [d.isoformat() for d in SCHED]
    known = {r["check_name"]: r["passed"] for r in out["A_calendar_known_checks"]}
    assert known["scheduled_sessions_only_after_last_observed"] == "True" and known["declared_scheduled_holidays_are_not_sessions"] == "True"


def test_pair_selection_dte_and_no_later_maturity(pair_run):
    con, _, result, out = pair_run
    got = {(t, w, d, e) for t, w, d, e in con.execute("SELECT DISTINCT ticker, win, trade_date, normalised_expiry FROM res.va_obs").fetchall()}
    assert got == expected_pair_chains()
    assert {e for *_, e in got} == {PAIR_C, PAIR_N} and LATER not in {e for *_, e in got}     # April ("December") contract excluded
    assert any(w == "current" and e == PAIR_N and d > PAIR_C for _, w, d, e in got)             # post-Feb-29 observations of N are kept (no cutoff)
    assert con.execute("SELECT count(*) FROM res.va_obs WHERE dte_sessions IS NULL").fetchone()[0] == 0
    for d, e, n in con.execute("SELECT DISTINCT trade_date, normalised_expiry, dte_sessions FROM res.va_obs").fetchall():
        assert n == dte(d, e), (d, e, n)
    assert dte(D(2024, 3, 14), PAIR_N) == 9 and con.execute(
        "SELECT dte_sessions FROM res.va_obs WHERE trade_date = DATE '2024-03-14' AND normalised_expiry = DATE '2024-03-28' LIMIT 1").fetchone()[0] == 9
    assert con.execute("SELECT min(dte_sessions) FROM res.va_obs WHERE normalised_expiry = DATE '2024-02-29'").fetchone()[0] == 0   # expiry session = 0
    phases = dict(con.execute("SELECT pair_phase, count(DISTINCT trade_date) FROM res.va_obs WHERE ticker = 'NIFTY' GROUP BY 1").fetchall())
    assert phases == {"pair_current_maturity": len([d for d in SESS if PREV[PAIR_C] < d <= PAIR_C]) - 1,   # -1: make_db deletes NIFTY 2024-02-12
                      "pair_next_maturity_during_current_cycle": len([d for d in SESS if PREV[PAIR_C] < d <= PAIR_C]),
                      "pair_next_maturity_own_cycle": len([d for d in SESS if PAIR_C < d <= LAST])}
    assert result["pair_validation"] == "passed"
    checks = {r["check_name"]: r for r in out["A_pair_validation"]}
    assert all(r["passed"] == "True" for r in checks.values()), checks
    assert "source=scheduled_weekday" in checks["next_expiry_has_calendar_index"]["detail"]
    assert "source=observed" in checks["current_expiry_has_calendar_index"]["detail"]
    assert str(LATER) in checks["no_contract_expiring_after_next_expiry_selected"]["detail"]


def test_selection_accounting_and_unobserved_later_contract(pair_run):
    con, _, _, out = pair_run
    rows = out["A_selection_summary"]
    n_all = con.execute("SELECT count(*) FROM res.va_obs_all").fetchone()[0]
    n_sel = con.execute("SELECT count(*) FROM res.va_obs").fetchone()[0]
    assert sum(int(r["n_obs"]) for r in rows) == n_all and sum(int(r["n_obs"]) for r in rows if r["selected"] == "True") == n_sel < n_all
    reasons = {r["exclusion_reason"] for r in rows if r["selected"] == "False"}
    assert reasons == {"contract_expiry_outside_selected_pair", "selected_expiry_in_other_phase"}
    later = [r for r in out["A_selection_detail_near_pair"] if r["normalised_expiry"] == str(LATER)]
    assert later and all(r["selected"] == "False" and r["n_dte_null"] == r["n_obs"] for r in later)   # beyond the horizon: unfixable and unselected, accounted for
    assert all(r["n_dte_null"] == "0" for r in out["A_selection_detail_near_pair"] if r["selected"] == "True")
    ver = {r["source"] for r in out["A_pair_expiry_verification"]}
    assert ver == {"options", "monthly_expiry_windows", "expiry_date_map"} or ver == {"options", "monthly_expiry_windows"}


def test_scheduled_session_dependence_and_special_session_sensitivity(pair_run, tmp_path_factory):
    _, _, _, out = pair_run
    dep = out["A_scheduled_session_dependence"]
    assert {r["normalised_expiry"] for r in dep} == {str(PAIR_N)}                                  # only the unobserved expiry depends on scheduled sessions
    assert all(r["n_dte_uses_scheduled_sessions"] == r["n_obs"] and r["n_dte_uses_special_session"] == "0" for r in dep)
    # declare a Saturday special session before the expiry: DTE shifts by one and the dependence block says so
    root = tmp_path_factory.mktemp("special")
    s2 = pair_settings(root, va_scheduled_special_sessions=["2024-03-23"])
    con = make_db(last_observed=LAST, bank_all=True, apr=True)
    va.run_variance_audit(con, s2, "sp-run")
    assert con.execute("SELECT session_source FROM res.va_calendar WHERE trade_date = DATE '2024-03-23'").fetchone()[0] == "scheduled_special"
    assert con.execute("SELECT dte_sessions FROM res.va_obs WHERE trade_date = DATE '2024-03-14' AND normalised_expiry = DATE '2024-03-28' LIMIT 1").fetchone()[0] == 10
    dep2 = read_dir(root, "sp-run")["A_scheduled_session_dependence"]
    assert all(r["n_dte_uses_special_session"] == r["n_obs"] for r in dep2)


def test_pair_validation_fails_loudly_when_the_pair_is_not_consecutive(tmp_path):
    s = pair_settings(tmp_path, va_pair_next_expiry="2024-04-25")                                   # skips Mar 28: not C's successor
    with pytest.raises(va.VarianceAuditError, match="next_expiry_follows_current_in_monthly_windows"):
        va.run_variance_audit(make_db(last_observed=LAST, bank_all=True, apr=True), s, "bad-pair")
    out = read_dir(tmp_path, "bad-pair")                                                          # CSVs are still written for inspection
    assert "A_pair_validation" in out


def test_all_history_mode_also_has_no_null_dte_for_listed_future_expiries(tmp_path):
    s = all_history(pair_settings(tmp_path))
    con = make_db(last_observed=LAST, bank_all=True, apr=True)
    va.run_variance_audit(con, s, "hist")
    assert con.execute("SELECT count(*) FROM res.va_obs WHERE dte_sessions IS NULL").fetchone()[0] == 0
    assert con.execute("SELECT max(trade_date) FROM res.va_calendar").fetchone()[0] == LATER           # horizon = latest monthly expiry
    rows = read_dir(tmp_path, "hist")["A_pair_validation"]
    assert [r["check_name"] for r in rows] == ["pair_mode_disabled_all_history"] and rows[0]["passed"] == "True"
