"""Pipeline tests of the estimator pilot on the multi-year crafted market (tests/test_variance_cycles.py): known prices, volumes and calendars."""
import csv
import dataclasses
import math
import shutil

import pytest

from embr.config import PROJECT_ROOT, load_settings
from embr.research import variance_audit as va
from embr.research import variance_pilot as vp

from .test_variance_cycles import D, FWD, M, VOL, make_db, read, settings_for

BASE_RATE = 0.06


def with_pilot(settings, **over):
    return dataclasses.replace(settings, variance_pilot={**settings.variance_pilot, **over})


@pytest.fixture(scope="module")
def pilot(tmp_path_factory):
    root = tmp_path_factory.mktemp("vp")
    con, _ = make_db(weak_cycle=M[9])
    s = settings_for(root)
    src_before = {t: con.execute(f"SELECT * FROM main.{t} ORDER BY ALL").fetchall() for t in ("opt_eod_normalised", "fut_eod_normalised", "monthly_expiry_windows")}
    result = vp.run_variance_pilot(con, s, "vp-run")
    return con, s, result, read_vp(root, "vp-run"), src_before


def read_vp(root, run):
    out = {}
    for fp in (root / f"research/audit/variance_pilot_{run}").glob("*.csv"):
        with open(fp, newline="", encoding="utf-8") as fh:
            out[fp.stem] = list(csv.DictReader(fh))
    return out


def reference_variance(ticker, thr, cal_days, rate=BASE_RATE):
    """Independent re-computation from the raw fixture: strikes F+100*(i-3), every OTM premium 30, K0 = F, volume per strike VOL[i]."""
    F = FWD[ticker]
    idx = [i for i, v in enumerate(VOL) if v >= thr]
    puts, calls = [i for i in idx if i < 3], [i for i in idx if i > 3]
    if 3 not in idx or not puts or not calls:
        return None
    K = [F + 100 * (i - 3) for i in range(7) if i in idx]
    # contiguous subsets in this market: every dK = 100 (endpoints and interior)
    S = sum(100.0 / (k * k) * 30.0 for k in K)
    T = cal_days / 365.0
    return 2.0 * math.exp(rate * T) / T * S


def test_validation_passes_keys_unique_and_nothing_dropped(pilot):
    con, _, result, out, _ = pilot
    assert result["validation"] == "passed" and all(r["passed"] == "True" for r in out["VP_validation"])
    n_chain = con.execute("SELECT count(*) FROM res.va_chain").fetchone()[0]
    assert con.execute("SELECT count(*) FROM res.vp_chain_results").fetchone()[0] == n_chain * 5 * 3 == result["result_rows"]
    assert con.execute("SELECT count(*) - count(DISTINCT (ticker, trade_date, normalised_expiry, volume_threshold, rate)) FROM res.vp_chain_results").fetchone()[0] == 0
    assert {r[0] for r in con.execute("SELECT DISTINCT rate_scenario FROM res.vp_chain_results").fetchall()} == {"base", "r0.0500", "r0.0700"}
    assert {r[0] for r in con.execute("SELECT DISTINCT volume_threshold FROM res.vp_chain_results").fetchall()} == {0.0, 1.0, 10.0, 100.0, 1000.0}


@pytest.mark.parametrize("ticker", ["NIFTY", "BANKNIFTY"])
def test_numbers_match_an_independent_reference_at_every_threshold(pilot, ticker):
    con, *_ = pilot
    row = con.execute("SELECT trade_date, normalised_expiry, dte_calendar_days FROM res.vp_chain_results WHERE ticker = ? AND maturity_role = 'current' "
                      "AND rate_scenario = 'base' AND volume_threshold = 0 AND dte_calendar_days BETWEEN 10 AND 20 ORDER BY trade_date DESC LIMIT 1", [ticker]).fetchone()
    d, e, days = row
    for thr, n_exp in ((0, 7), (1, 7), (10, 5), (100, 3), (1000, None)):
        r = con.execute("SELECT status, failure_reason, variance, iv, n_strikes, n_put_strikes, n_call_strikes, k0, forward_correction, maturity_years FROM res.vp_chain_results "
                        "WHERE ticker = ? AND trade_date = ? AND normalised_expiry = ? AND volume_threshold = ? AND rate_scenario = 'base'", [ticker, d, e, thr]).fetchone()
        ref = reference_variance(ticker, thr, days)
        if ref is None:
            assert r[0] == "failed" and r[1] == "missing_put_wing"           # only the 5000-volume ATM strike survives 1000
            continue
        assert r[0] == "ok" and r[4] == n_exp and r[7] == FWD[ticker] and r[8] == 0.0
        assert r[2] == pytest.approx(ref, rel=1e-12) and r[3] == pytest.approx(math.sqrt(ref), rel=1e-12) and r[9] == pytest.approx(days / 365.0)
        assert r[5] == r[6] == (n_exp - 1) // 2


def test_liquidity_scenarios_change_the_strip_and_attrition_is_reported(pilot):
    con, _, _, out, _ = pilot
    per = dict(con.execute("SELECT volume_threshold, max(n_strikes) FROM res.vp_chain_results WHERE rate_scenario = 'base' GROUP BY 1").fetchall())
    assert per == {0.0: 7, 1.0: 7, 10.0: 5, 100.0: 3, 1000.0: 0}
    ok = dict(con.execute("SELECT volume_threshold, count(*) FILTER (WHERE status = 'ok') FROM res.vp_chain_results WHERE rate_scenario = 'base' GROUP BY 1").fetchall())
    assert ok[0.0] == ok[1.0] > ok[10.0] * 0 and ok[1000.0] == 0
    lq = [r for r in out["VP_liquidity_sensitivity"] if r["thr_a"] == "100.0" and r["thr_b"] == "1000.0"]
    assert lq and sum(int(r["n_ok_a_failed_b"]) for r in lq) == sum(int(r["n_ok_a"]) for r in lq) == ok[100.0]
    fs = [r for r in out["VP_failure_summary"] if r["failure_reason"] == "missing_put_wing" and r["volume_threshold"] == "1000.0"]
    assert fs and all(r["failure_class"] == "insufficient_data" for r in fs)


def test_expiry_day_observations_fail_and_are_kept(pilot):
    con, *_ = pilot
    rows = con.execute("SELECT status, failure_class, failure_reason, maturity_years FROM res.vp_chain_results WHERE dte_calendar_days = 0").fetchall()
    assert len(rows) == 2 * 17 * 5 * 3                                                       # 17 expiry-day chains per ticker, every scenario
    assert set(rows) == {("failed", "invalid_input", "nonpositive_maturity", 0.0)}


def test_warnings_are_diagnostics_not_filters(pilot):
    con, *_ = pilot
    r = con.execute("SELECT warnings, warning_count FROM res.vp_chain_results WHERE status = 'ok' AND volume_threshold = 0 AND rate_scenario = 'base' LIMIT 1").fetchone()
    assert "narrow_wing" in r[0] and "few_strikes" in r[0] and r[1] >= 2                      # +/-1.5% reach and 7 strikes: flagged, still computed
    assert con.execute("SELECT count(*) FROM res.vp_chain_results WHERE status = 'ok' AND warning_count = 0 AND volume_threshold = 0").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM res.vp_chain_results WHERE warnings LIKE '%scheduled_sessions_in_dte%'").fetchone()[0] == 0   # data covers every expiry
    # parity forward equals the futures forward in this market (C = P at K0)
    assert con.execute("SELECT max(abs(forward_parity_diff_bps)) FROM res.vp_chain_results WHERE status = 'ok' AND volume_threshold = 0").fetchone()[0] == pytest.approx(0.0, abs=1e-9)


def test_strike_detail_allows_independent_reconstruction(pilot):
    _, _, _, out, _ = pilot
    detail = out["VP_strike_detail"]
    groups = {}
    for r in detail:
        groups.setdefault((r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"], r["volume_threshold"], r["k0_policy"]), []).append(r)
    assert {(k[0], k[1]) for k in groups} == {(t, ro) for t in FWD for ro in ("current", "next")}      # one representative chain per ticker and role
    assert {k[4] for k in groups} == {"0.0", "1.0", "10.0", "100.0"}                                    # threshold 1000 fails: nothing to reconstruct
    assert {k[5] for k in groups} == {"baseline", "k0_two_leg", "k0_any_leg"}
    for rows in groups.values():
        F, k0, T, r = (float(rows[0][c]) for c in ("forward", "k0", "maturity_years", "rate"))
        K = [float(x["strike"]) for x in rows]
        Q = [float(x["premium"]) for x in rows]
        dk = [K[1] - K[0]] + [(K[i + 1] - K[i - 1]) / 2 for i in range(1, len(K) - 1)] + [K[-1] - K[-2]]
        S = sum(d / (k * k) * q for d, k, q in zip(dk, K, Q))
        var = 2 * math.exp(r * T) / T * S - (F / k0 - 1) ** 2 / T
        assert [float(x["delta_k"]) for x in rows] == pytest.approx(dk)
        assert float(rows[0]["strip_sum"]) == pytest.approx(S, rel=1e-12) and float(rows[0]["variance"]) == pytest.approx(var, rel=1e-12)
        assert float(rows[-1]["cumulative_contribution"]) == pytest.approx(S, rel=1e-12)
        assert [x["side"] for x in rows].count("k0") == 1 and k0 in K


def test_scheduled_sessions_flagged_but_do_not_change_T(tmp_path):
    last = D(2024, 6, 10)
    s = settings_for(tmp_path, va_schedule_known_through="2024-12-31")
    con, _ = make_db(last_obs=last)
    vp.run_variance_pilot(con, s, "tail")
    rows = con.execute("SELECT n_scheduled_sessions_in_dte, warnings, maturity_years, dte_calendar_days FROM res.vp_chain_results WHERE normalised_expiry = ? AND status = 'ok' "
                       "AND volume_threshold = 0 AND rate_scenario = 'base'", [M[17]]).fetchall()
    assert rows and all(n > 0 and "scheduled_sessions_in_dte" in w and abs(t - c / 365.0) < 1e-12 for n, w, t, c in rows)   # flagged; T is calendar-based
    assert con.execute("SELECT count(*) FROM res.vp_chain_results WHERE normalised_expiry = ? AND warnings NOT LIKE '%scheduled_sessions_in_dte%'", [M[16]]).fetchone()[0] > 0


def test_duplicate_contracts_fail_the_chain_and_nothing_else(tmp_path):
    con, _ = make_db()
    con.execute("INSERT INTO main.opt_eod_normalised SELECT ticker, trade_date, expiry, normalised_expiry, instrument_key || '|dup', strike, option_type, close, last, "
                "settlement_price, volume, trade_count, open_interest FROM main.opt_eod_normalised WHERE ticker = 'NIFTY' AND normalised_expiry = ? AND trade_date = ? AND strike = 20000 AND option_type = 'CE'",
                [M[5], max(d for (d,) in con.execute("SELECT trade_date FROM main.opt_eod_normalised WHERE normalised_expiry = ? AND trade_date <= ?", [M[5], M[5] - __import__("datetime").timedelta(days=10)]).fetchall())])
    s = settings_for(tmp_path)
    vp.run_variance_pilot(con, s, "dup")
    bad = con.execute("SELECT count(*), count(DISTINCT (volume_threshold, rate)), min(duplicate_rows), any_value(failure_reason) FROM res.vp_chain_results WHERE failure_reason = 'duplicate_contract'").fetchone()
    assert bad == (15, 15, 1, "duplicate_contract")
    assert con.execute("SELECT count(*) FROM res.vp_chain_results WHERE duplicate_rows > 0 AND failure_reason <> 'duplicate_contract'").fetchone()[0] == 0


def test_no_mutation_of_sources_and_determinism(pilot, tmp_path):
    con, s, result, out, before = pilot
    for t, rows in before.items():
        assert con.execute(f"SELECT * FROM main.{t} ORDER BY ALL").fetchall() == rows
    assert not con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name LIKE 'iv_%'").fetchone()[0]          # frozen IV objects are never created or touched here
    con2, _ = make_db(weak_cycle=M[9])
    s2 = settings_for(tmp_path)
    vp.run_variance_pilot(con2, s2, "vp-run")
    a, b = s.root / "research/audit/variance_pilot_vp-run", tmp_path / "research/audit/variance_pilot_vp-run"
    files = sorted(p.name for p in a.iterdir())
    assert files == sorted(p.name for p in b.iterdir()) and "VP_FINDINGS_DRAFT.md" in files and "VP_run_fingerprint.csv" in files and "VP_verification.csv" in files
    for name in files:
        assert (a / name).read_bytes() == (b / name).read_bytes(), name


def test_scope_guards_and_reuse_flag(tmp_path):
    con, _ = make_db()
    s = settings_for(tmp_path)
    pair = dataclasses.replace(s, variance_audit={**s.variance_audit, "va_pair_current_expiry": "2024-02-29", "va_pair_next_expiry": "2024-03-28"})
    with pytest.raises(vp.VariancePilotError, match="all-history"):
        vp.run_variance_pilot(con, pair, "x")
    with pytest.raises(vp.VariancePilotError, match="reuse-audit-tables"):
        vp.run_variance_pilot(con, s, "y", reuse_audit_tables=True)                       # no audit tables yet
    vp.run_variance_pilot(con, s, "z")
    again = vp.run_variance_pilot(con, s, "z2", reuse_audit_tables=True)                   # full history tables present: accepted
    assert again["reused_audit_tables"] is True and again["validation"] == "passed"
    with pytest.raises(vp.VariancePilotError, match="vp_contribution_bands"):
        vp.run_variance_pilot(con, with_pilot(s, vp_contribution_bands=[0.03, 0.10]), "w")


def test_context_block_uses_the_frozen_baseline_read_only(tmp_path):
    con, _ = make_db()
    s0 = settings_for(tmp_path)
    vp.run_variance_pilot(con, s0, "noctx")
    assert "VP_iv_context" not in read_vp(tmp_path, "noctx")                                # table absent: block skipped, not an error
    con.execute("""CREATE TABLE res.iv_ctx AS SELECT ticker, trade_date, normalised_expiry, 0.18 AS iv, 'base' AS rate_scenario, 'OK' AS solver_status, 'primary' AS moneyness_band
                   FROM res.vp_chain_results WHERE rate_scenario = 'base' AND volume_threshold = 0 AND maturity_role = 'current'""")
    s1 = with_pilot(s0, vp_context_iv_table="res.iv_ctx")
    vp.run_variance_pilot(con, s1, "ctx", reuse_audit_tables=True)
    ctx = read_vp(tmp_path, "ctx")["VP_iv_context"]
    assert ctx and {r["maturity_role"] for r in ctx} == {"current"}
