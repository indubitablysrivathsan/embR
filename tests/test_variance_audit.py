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


def make_db():
    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA canon; CREATE SCHEMA ref; CREATE SCHEMA res")
    con.execute("CREATE TABLE cal(trade_date DATE)")
    con.executemany("INSERT INTO cal VALUES (?)", [(d,) for d in SESS])
    con.execute("CREATE TABLE tk AS SELECT ticker, CAST(f AS DOUBLE) AS f, CAST(k0 AS DOUBLE) AS k0 FROM (VALUES ('NIFTY', 21500.0, 21000.0), "
                "('BANKNIFTY', 48500.0, 48000.0), ('FINNIFTY', 19000.0, 18500.0)) t(ticker, f, k0)")
    con.execute("""CREATE TABLE ex AS SELECT * FROM (VALUES
        ('NIFTY', DATE '2023-12-28'), ('NIFTY', DATE '2024-01-25'), ('NIFTY', DATE '2024-02-29'), ('NIFTY', DATE '2024-03-28'),
        ('NIFTY', DATE '2024-01-04'),                      -- weekly: must never enter the monthly windows
        ('BANKNIFTY', DATE '2024-01-25'), ('FINNIFTY', DATE '2024-01-25')) t(ticker, expiry)""")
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
        (DATE '2024-02-29', DATE '2024-01-25'), (DATE '2024-03-28', DATE '2024-02-29')) m(cur, prev)""")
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
    settings = load_settings(root, env={})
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
    settings = load_settings(tmp_path, env={})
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
    assert all(int(r["n_violations"]) == 0 for r in checks.values()), checks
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
    assert result["blocks"] == len(out) - 1 == 32 and "index" in out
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
    s2 = load_settings(tmp_path, env={})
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
