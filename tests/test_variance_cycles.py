"""Rolling monthly-cycle audit over a multi-year crafted market with known answers.

18 monthly expiries (last Thursday; moved to the prior session when a holiday), holidays, an observed Saturday and Sunday special session,
strike volumes graded 5/50/500/5000/500/50/5 so every volume threshold matters, an optional data end before the last expiry (scheduled
sessions), and one deliberately weak NIFTY cycle.
"""
import csv
import dataclasses
import datetime as dt
import shutil

import duckdb
import pytest

from embr.config import PROJECT_ROOT, load_settings
from embr.research import variance_audit as va
from embr.research import variance_summary as vs

D = dt.date
HOLS = {D(2023, 1, 26), D(2023, 4, 7), D(2023, 8, 15), D(2023, 10, 2), D(2023, 12, 25), D(2024, 1, 26), D(2024, 3, 25), D(2024, 5, 1)}
OBS_SPECIAL = [D(2023, 11, 12), D(2024, 1, 20)]                 # Sunday Muhurat-like and Saturday Budget-like sessions, present in the data
START, END = D(2022, 10, 3), D(2024, 6, 27)
VOL = [5, 50, 500, 5000, 500, 50, 5]
FWD = {"NIFTY": 20000.0, "BANKNIFTY": 40000.0}


def last_thursday(y, m):
    d = D(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)
    while d.weekday() != 3:
        d -= dt.timedelta(days=1)
    return d


RAW = [last_thursday(2023 + (m - 1) // 12, (m - 1) % 12 + 1) for m in range(1, 19)]


def normalise(d):
    while d in HOLS or d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


M = [normalise(d) for d in RAW]                                  # M[0] .. M[17] normalised monthly expiries
assert any(r != n for r, n in zip(RAW, M))                       # at least one raw expiry differs from its normalised one


def observed_sessions(last_obs):
    out, d = [], START
    while d <= last_obs:
        if d.weekday() < 5 and d not in HOLS:
            out.append(d)
        d += dt.timedelta(days=1)
    return sorted(out + [x for x in OBS_SPECIAL if x <= last_obs])


def full_sessions(last_obs, holidays=(), specials=(), known_through=D(2026, 12, 31)):
    sess = observed_sessions(last_obs)
    horizon = min(M[-1], known_through)
    d = last_obs + dt.timedelta(days=1)
    while d <= horizon:
        if d.weekday() < 5 and d not in holidays:
            sess.append(d)
        d += dt.timedelta(days=1)
    sess += [x for x in specials if last_obs < x <= horizon and x not in sess]
    return sorted(sess)


def make_db(last_obs=END, weak_cycle=None):
    sess = observed_sessions(last_obs)
    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA canon; CREATE SCHEMA ref; CREATE SCHEMA res")
    con.execute("CREATE TABLE cal(trade_date DATE)")
    con.executemany("INSERT INTO cal VALUES (?)", [(d,) for d in sess])
    con.execute("CREATE TABLE tk(ticker VARCHAR, f DOUBLE)")
    con.executemany("INSERT INTO tk VALUES (?, ?)", list(FWD.items()))
    con.execute("CREATE TABLE ex(ticker VARCHAR, raw_expiry DATE, norm DATE)")
    con.executemany("INSERT INTO ex VALUES (?, ?, ?)", [(t, r, n) for t in FWD for r, n in zip(RAW, M)])
    con.execute("CREATE TABLE vol(i INTEGER, v INTEGER)")
    con.executemany("INSERT INTO vol VALUES (?, ?)", list(enumerate(VOL)))
    con.execute("""CREATE TABLE main.opt_eod_normalised AS
        SELECT k.ticker, c.trade_date, e.raw_expiry AS expiry, e.norm AS normalised_expiry,
               k.ticker || '|' || strftime(e.raw_expiry, '%Y%m%d') || '|' || CAST(CAST(k.f + 100 * (v.i - 3) AS INTEGER) AS VARCHAR) || '|' || ty.t AS instrument_key,
               k.f + 100 * (v.i - 3) AS strike, ty.t AS option_type,
               greatest(CASE WHEN ty.t = 'CE' THEN -100.0 * (v.i - 3) ELSE 100.0 * (v.i - 3) END, 0) + 30 AS close,
               greatest(CASE WHEN ty.t = 'CE' THEN -100.0 * (v.i - 3) ELSE 100.0 * (v.i - 3) END, 0) + 30 AS last,
               greatest(CASE WHEN ty.t = 'CE' THEN -100.0 * (v.i - 3) ELSE 100.0 * (v.i - 3) END, 0) + 30 AS settlement_price,
               v.v AS volume, CAST(NULL AS BIGINT) AS trade_count, 1000 AS open_interest
        FROM tk k JOIN ex e ON e.ticker = k.ticker CROSS JOIN cal c CROSS JOIN vol v CROSS JOIN (VALUES ('CE'), ('PE')) ty(t)
        WHERE c.trade_date <= e.norm AND c.trade_date >= e.norm - 100""")
    if weak_cycle is not None:      # NIFTY contract expiring weak_cycle: only the three central strikes are ever listed
        con.execute("DELETE FROM main.opt_eod_normalised WHERE ticker = 'NIFTY' AND normalised_expiry = ? AND (strike <= 19800 OR strike >= 20200)", [weak_cycle])
    con.execute("""CREATE TABLE main.fut_eod_normalised AS
        SELECT k.ticker, c.trade_date, e.norm AS normalised_expiry, k.ticker || 'FUT' || strftime(e.raw_expiry, '%Y%m%d') AS instrument_key, k.f AS close
        FROM tk k JOIN ex e ON e.ticker = k.ticker CROSS JOIN cal c WHERE c.trade_date <= e.norm AND c.trade_date >= e.norm - 100""")
    con.execute("CREATE TABLE canon.idx_eod AS SELECT k.ticker, c.trade_date, k.f AS close FROM tk k CROSS JOIN cal c")
    con.execute("CREATE TABLE canon.fut_eod AS SELECT ticker, trade_date FROM main.fut_eod_normalised")
    con.execute("""CREATE TABLE main.monthly_expiry_windows AS
        SELECT ticker, norm AS current_expiry, lag(norm) OVER (PARTITION BY ticker ORDER BY norm) AS previous_expiry FROM ex""")
    con.execute("""CREATE VIEW main.opt_monthly_1m AS
        SELECT o.*, w.previous_expiry AS window_start_expiry, w.current_expiry AS window_end_expiry
        FROM main.opt_eod_normalised o JOIN main.monthly_expiry_windows w ON o.ticker = w.ticker AND o.normalised_expiry = w.current_expiry
        WHERE w.previous_expiry IS NOT NULL AND o.trade_date > w.previous_expiry AND o.trade_date <= w.current_expiry""")
    con.execute("CREATE TABLE ref.expiry_date_map AS SELECT ticker, raw_expiry, norm AS normalised_expiry, 'x' AS reason FROM ex WHERE raw_expiry <> norm")
    return con, sess


def settings_for(tmp_path, **over):
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config", dirs_exist_ok=True)
    s = load_settings(tmp_path, env={})
    return dataclasses.replace(s, variance_audit={**s.variance_audit, "va_pair_current_expiry": None, "va_pair_next_expiry": None,
                                                  "va_scheduled_holidays": [], "va_scheduled_special_sessions": [], **over})


def read(root, run):
    out = {}
    for fp in (root / f"research/audit/variance_feasibility_{run}").glob("*.csv"):
        with open(fp, newline="", encoding="utf-8") as fh:
            out[fp.stem] = list(csv.DictReader(fh))
    return out


def expected_chains(sess, resolvable=lambda e: True):
    s = set(sess)
    chains = {}
    for t in FWD:
        for k in range(1, 18):
            if resolvable(M[k]):
                for d in sess:
                    if M[k - 1] < d <= M[k] and d >= M[k] - dt.timedelta(days=100):
                        chains[(t, "current", d, M[k])] = (M[k], M[k + 1] if k + 1 <= 17 else None)
        for k in range(2, 18):
            if resolvable(M[k]):
                for d in sess:
                    if M[k - 2] < d <= M[k - 1] and d >= M[k] - dt.timedelta(days=100):
                        chains[(t, "next", d, M[k])] = (M[k - 1], M[k])
    return chains


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    root = tmp_path_factory.mktemp("cyc")
    con, sess = make_db(weak_cycle=M[9])
    s = settings_for(root)
    result = va.run_variance_audit(con, s, "cyc-run")
    return con, s, sess, result, read(root, "cyc-run")


def test_rolling_pairs_and_three_phase_assignment(full):
    con, _, sess, _, out = full
    exp = expected_chains(sess)
    # NIFTY's weak cycle only loses strikes, never chains
    got = {(t, w, d, e): (c, n) for t, w, d, e, c, n in con.execute(
        "SELECT ticker, win, trade_date, normalised_expiry, cycle_current_expiry, cycle_next_expiry FROM res.va_chain").fetchall()}
    assert got == exp
    cyc = {(r["ticker"], r["cycle_current_expiry"]): r for r in out["H_cycle_inventory"]}
    for t in FWD:
        assert {c for (tt, c) in cyc if tt == t} == {str(M[k]) for k in range(1, 18)}
        for k in range(1, 18):
            r = cyc[(t, str(M[k]))]
            p1 = sum(1 for (tt, w, d, e), (c, n) in exp.items() if tt == t and w == "current" and c == M[k])
            p2 = sum(1 for (tt, w, d, e), (c, n) in exp.items() if tt == t and w == "next" and c == M[k])
            p3 = sum(1 for (tt, w, d, e), (c, n) in exp.items() if tt == t and w == "current" and c == (M[k + 1] if k < 17 else None))
            assert (int(r["n_chains_phase1_current_maturity"]), int(r["n_chains_phase2_next_maturity_in_current_cycle"]),
                    int(r["n_chains_phase3_next_maturity_in_own_cycle"])) == (p1, p2, p3), (t, M[k])
            assert r["cycle_next_expiry"] == (str(M[k + 1]) if k < 17 else "")


def test_first_and_last_cycle_edges(full):
    _, _, _, _, out = full
    inv = [r for r in out["H_cycle_inventory"] if r["ticker"] == "NIFTY"]
    first, last = inv[0], inv[-1]
    assert first["cycle_current_expiry"] == str(M[1]) and first["is_first_cycle"] == "True"      # M[0] has no previous expiry: no window of its own
    assert last["cycle_current_expiry"] == str(M[17]) and last["is_last_cycle"] == "True"
    assert last["next_maturity_not_in_windows"] == "True" and last["phase2_absent"] == "True" and last["phase3_absent"] == "True"
    assert last["n_chains_phase1_current_maturity"] != "0"
    assert sum(r["is_first_cycle"] == "True" for r in inv) == 1 == sum(r["is_last_cycle"] == "True" for r in inv)
    info = {r["check_name"]: r["detail"] for r in out["A_cycle_validation"] if r["check_name"].startswith("info_")}
    assert info["info_first_cycle:NIFTY"].startswith(str(M[1])) and "none" in info["info_last_cycle:NIFTY"]


def test_no_leakage_no_duplicates_and_validation_passes(full):
    con, _, _, result, out = full
    assert result["pair_validation"] == "passed"
    assert all(r["passed"] == "True" for r in out["A_cycle_validation"])
    assert con.execute("SELECT count(*) - count(DISTINCT (instrument_key, trade_date)) FROM res.va_obs").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM res.va_obs WHERE normalised_expiry NOT IN (cycle_current_expiry, cycle_next_expiry)").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM res.va_obs WHERE cycle_next_expiry IS NOT NULL AND normalised_expiry > cycle_next_expiry").fetchone()[0] == 0
    # the observation total equals the sum over cycles: nothing counted twice
    assert con.execute("SELECT sum(n_observations) FROM res.va_cycles").fetchone()[0] == con.execute("SELECT count(*) FROM res.va_obs").fetchone()[0]
    # raw labels are not interchangeable with normalised expiries: no selected row carries a raw expiry that was moved
    moved = [str(r) for r, n in zip(RAW, M) if r != n]
    assert con.execute("SELECT count(*) FROM res.va_obs WHERE CAST(normalised_expiry AS VARCHAR) IN (SELECT unnest(?))", [moved]).fetchone()[0] == 0


def test_dte_with_holidays_and_observed_special_sessions(full):
    con, _, sess, _, out = full
    idx = {d: i for i, d in enumerate(full_sessions(END))}
    assert idx and set(sess) == set(full_sessions(END))                                  # data runs through the last expiry: nothing scheduled
    for d, e, n in con.execute("SELECT DISTINCT trade_date, normalised_expiry, dte_sessions FROM res.va_obs").fetchall():
        assert n is not None and n >= 0 and n == idx[e] - idx[d]
    assert con.execute("SELECT min(dte_sessions) FROM res.va_obs").fetchone()[0] == 0     # expiry session = 0
    weekend = {r["trade_date"]: r["session_source"] for r in out["A_calendar_weekend_sessions"]}
    assert weekend == {"2023-11-12": "observed", "2024-01-20": "observed"}                # observed special sessions stay valid sessions
    # holiday handling: expiry moved off a holiday; sessions skip holidays when counting
    assert D(2023, 1, 26) in HOLS and M[0] == D(2023, 1, 25)
    assert con.execute("SELECT dte_sessions FROM res.va_obs WHERE trade_date = DATE '2024-03-22' AND normalised_expiry = ? LIMIT 1", [M[14]]).fetchone()[0] == idx[M[14]] - idx[D(2024, 3, 22)]
    hard = [r for r in out["A_dte_validation"] if r["check_type"] == "hard"]
    assert hard and all(int(r["n_violations"]) == 0 for r in hard)


def test_low_sample_flags_and_cycle_level_results_are_kept(full):
    _, _, _, _, out = full
    for r in out["H_cycle_strip"]:
        assert (r["low_sample"] == "True") == (int(r["n_chains"]) < 5)
    for name in ("G_strike_counts", "G_truncation_points", "G_band_coverage", "G_sd_coverage", "G_gap_distribution"):
        assert out[name] and all((r["low_sample"] == "True") == (int(r["n_chains"] if "n_chains" in r else r["n_chains_two_sided"]) < 30) for r in out[name]), name
    thresholds = {r["volume_threshold"] for r in out["H_cycle_strip"]}
    assert thresholds == {"0", "1", "10", "100", "1000"}
    assert {r["maturity_role"] for r in out["H_cycle_strip"]} == {"current", "next"} and {r["ticker"] for r in out["H_cycle_strip"]} == set(FWD)


def test_liquidity_sensitivity_and_pooling_cannot_hide_a_weak_cycle(full):
    _, _, _, _, out = full
    def band(role, thr, b, ticker):
        return [r for r in out["H_historical_band_coverage"] if r["ticker"] == ticker and r["maturity_role"] == role
                and r["volume_threshold"] == thr and float(r["band"]) == b]
    # the weak NIFTY cycle only has the central +/-100 strikes: pooled shares stay high, the cycle minimum shows it
    cells = {r["dte_group"]: r for r in band("current", "0", 0.01, "NIFTY")}
    cyc = {(r["dte_group"]): r for r in out["H_cycle_strip"] if r["ticker"] == "NIFTY" and r["cycle_current_expiry"] == str(M[9])
           and r["maturity_role"] == "current" and r["volume_threshold"] == "0"}
    checked = 0
    for g, r in cells.items():
        assert float(r["pooled_share"]) > 0.85
        if cyc[g]["low_sample"] == "False":                      # adequately sampled weak-cycle cell: pooling hides it, the minimum does not
            assert float(r["pooled_share"]) < 1.0 and float(r["cycle_share_min"]) == 0.0
            checked += 1
        else:                                                    # too few chains: excluded from cycle distributions and flagged, never used as evidence
            assert float(r["cycle_share_min"]) == 1.0 and int(cyc[g]["n_chains"]) < 5
    assert checked >= 2
    adequate_groups = {g for g, r in cyc.items() if r["low_sample"] == "False"}
    weakest = [r for r in out["H_weakest_cycles"] if r["ticker"] == "NIFTY" and r["maturity_role"] == "current" and r["volume_threshold"] == "0"
               and float(r["band"]) == 0.01 and r["rank_from_worst"] == "1" and r["dte_group"] in adequate_groups]
    assert len(weakest) == len(adequate_groups) >= 2
    assert all(r["cycle_current_expiry"] == str(M[9]) and float(r["share_covering"]) == 0.0 for r in weakest)
    assert not [r for r in out["H_weakest_cycles"] if r["ticker"] == "NIFTY" and r["cycle_current_expiry"] == str(M[9])
                and r["dte_group"] not in adequate_groups and r["maturity_role"] == "current" and r["volume_threshold"] == "0"]   # low-sample cell is never listed
    # coverage falls as the volume filter tightens (strike volumes 5/50/500/5000/500/50/5; strikes are 100 points apart on a 20000 forward)
    def share(thr, ticker="NIFTY", b=0.01):
        rows = [r for r in out["H_historical_band_coverage"] if r["ticker"] == ticker and r["volume_threshold"] == thr and float(r["band"]) == b and r["maturity_role"] == "current"]
        return max(float(r["pooled_share"]) for r in rows)
    assert share("0") >= share("1") >= share("10") >= share("100") >= share("1000") == 0.0
    assert share("100") == 0.0 and share("10") > 0.0                                            # volume 500 strikes only reach +/-0.5%
    strip = [r for r in out["H_cycle_strip"] if r["ticker"] == "BANKNIFTY" and r["volume_threshold"] == "1000"]
    assert all(float(r["share_two_sided"]) == 0.0 for r in strip)                                # only the 5000-volume ATM strike survives 1000
    strip100 = [r for r in out["H_cycle_strip"] if r["ticker"] == "BANKNIFTY" and r["volume_threshold"] == "100"]
    assert all(float(r["share_two_sided"]) == 1.0 and float(r["puts_median"]) == 1.0 and float(r["calls_median"]) == 1.0 for r in strip100)


def test_role_and_ticker_comparisons_exist_and_are_not_pooled(full):
    _, _, _, _, out = full
    rc = out["H_role_comparison"]
    assert rc and {r["ticker"] for r in rc} == set(FWD)
    tc = out["H_ticker_comparison"]
    assert tc and {(r["ticker_a"], r["ticker_b"]) for r in tc} == {("BANKNIFTY", "NIFTY")}


def test_scheduled_tail_special_sessions_and_unresolvable_expiries(tmp_path):
    last = D(2024, 6, 10)                                                            # data ends before the final expiry (Jun 27)
    # (a) calendar known through the final expiry, a declared Saturday special session
    s = settings_for(tmp_path, va_scheduled_special_sessions=["2024-06-15"], va_schedule_known_through="2024-12-31")
    con, sess = make_db(last_obs=last)
    out = va.run_variance_audit(con, s, "tail-a")
    idx = {d: i for i, d in enumerate(full_sessions(last, specials=[D(2024, 6, 15)]))}
    assert all(src.startswith("scheduled") for d, src in con.execute("SELECT trade_date, session_source FROM res.va_calendar WHERE trade_date > ?", [last]).fetchall())
    assert con.execute("SELECT session_source FROM res.va_calendar WHERE trade_date = DATE '2024-06-15'").fetchone()[0] == "scheduled_special"
    for d, e, n in con.execute("SELECT DISTINCT trade_date, normalised_expiry, dte_sessions FROM res.va_obs").fetchall():
        assert n == idx[e] - idx[d] and n >= 0
    assert con.execute("SELECT count(*) FROM res.va_obs WHERE normalised_expiry = ?", [M[17]]).fetchone()[0] > 0
    assert out["pair_validation"] == "passed"
    # (b) holiday list known only up to before the final expiry: its rows are excluded, reported and the run still validates
    s2 = settings_for(tmp_path / "b", va_schedule_known_through="2024-05-31")
    con2, _ = make_db(last_obs=last)
    va.run_variance_audit(con2, s2, "tail-b")
    ex = con2.execute("SELECT exclusion_reason, count(*) FROM res.va_obs_all WHERE NOT selected GROUP BY 1").fetchall()
    assert dict(ex).get("dte_unresolvable_beyond_known_calendar", 0) > 0
    assert con2.execute("SELECT count(*) FROM res.va_obs WHERE dte_sessions IS NULL").fetchone()[0] == 0
    assert con2.execute("SELECT count(*) FROM res.va_obs WHERE normalised_expiry = ?", [M[17]]).fetchone()[0] == 0
    rows = read(tmp_path / "b", "tail-b")["A_selection_summary"]
    assert any(r["exclusion_reason"] == "dte_unresolvable_beyond_known_calendar" and r["selected"] == "False" for r in rows)


def test_findings_draft_is_generated_from_the_csvs(full):
    _, s, _, result, _ = full
    from pathlib import Path
    text = (Path(result["out_dir"]) / "FINDINGS_DRAFT.md").read_text(encoding="utf-8")
    assert "Cycles covered" in text and "no claim" in text.lower() and "low sample" in text.lower()
    assert "NIFTY" in text and "BANKNIFTY" in text
