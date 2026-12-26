"""K0 / wing liquidity policies, strike-gap diagnostics, sample comparability, independent verification and run comparison on crafted real-shaped chains.

Market: NIFTY forward 20000, strikes 19700..20300 (idx 0..6), every OTM close 30, wing volumes 5/50/500/5000/500/50/5. Injected cases (all NIFTY, 14 calendar days to expiry):
  A  K0 put volume 0 and close 36 (call normal)        B  both K0 legs volume 0          C  K0 put close 0 (invalid), call normal
  D  strike 19900 unlisted (a gap)                     E  idx 0 and idx 6 (19700 / 20300) volume 0 (zero-volume wings)
"""
import csv
import math
import shutil

import pytest

from embr.research import variance_pilot as vp
from embr.research import variance_pilot_compare as cmp_
from embr.research import variance_pilot_verify as ver

from .test_variance_cycles import FWD, M, make_db, settings_for
from .test_variance_pilot import read_vp

RATE = 0.06
CASE_EXPIRY = {"A": M[4], "B": M[5], "C": M[6], "D": M[7], "E": M[8]}


def ref(F, pts, cal_days, rate=RATE, normal=None):
    """pts = [(K, Q)] ascending, K0 included. Plain-Python reference for dK, S, variance, gaps."""
    n = len(pts)
    dk = [pts[1][0] - pts[0][0]] + [(pts[i + 1][0] - pts[i - 1][0]) / 2 for i in range(1, n - 1)] + [pts[-1][0] - pts[-2][0]]
    S = sum(d / (k * k) * q for d, (k, q) in zip(dk, pts))
    T = cal_days / 365.0
    k0 = max(k for k, _ in pts if k <= F)
    var = 2 * math.exp(rate * T) / T * S - (F / k0 - 1) ** 2 / T
    out = dict(var=var, iv=math.sqrt(var), S=S, dk=dk, T=T)
    if normal:
        out["excess"] = (S - sum(min(d, normal) / (k * k) * q for d, (k, q) in zip(dk, pts))) / S
        out["max_gap"] = max(pts[i + 1][0] - pts[i][0] for i in range(n - 1))
    return out


def strip_pts(thr, q0, volumes=(5, 50, 500, 5000, 500, 50, 5), skip=(), F=20000.0):
    pts = []
    for i, v in enumerate(volumes):
        if v >= thr and i not in skip:
            pts.append((F + 100 * (i - 3), q0 if i == 3 else 30.0))
    return pts


@pytest.fixture(scope="module")
def policy_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("pol")
    con, _ = make_db()
    dates = {}
    for case, e in CASE_EXPIRY.items():
        d = con.execute("SELECT trade_date FROM main.opt_eod_normalised WHERE ticker = 'NIFTY' AND normalised_expiry = ? AND date_diff('day', trade_date, normalised_expiry) = 14 LIMIT 1", [e]).fetchone()[0]
        dates[case] = d
    def where(case, strike=20000.0, typ=None):
        return ("ticker = 'NIFTY' AND normalised_expiry = ? AND trade_date = ? AND strike = ?" + (f" AND option_type = '{typ}'" if typ else ""), [CASE_EXPIRY[case], dates[case], strike])
    w, a = where("A", typ="PE"); con.execute(f"UPDATE main.opt_eod_normalised SET volume = 0, close = 36 WHERE {w}", a)
    w, a = where("B"); con.execute(f"UPDATE main.opt_eod_normalised SET volume = 0 WHERE {w}", a)
    w, a = where("C", typ="PE"); con.execute(f"UPDATE main.opt_eod_normalised SET close = 0 WHERE {w}", a)
    w, a = where("D", strike=19900.0); con.execute(f"DELETE FROM main.opt_eod_normalised WHERE {w}", a)
    for k in (19700.0, 20300.0):
        w, a = where("E", strike=k); con.execute(f"UPDATE main.opt_eod_normalised SET volume = 0 WHERE {w}", a)
    s = settings_for(root)
    result = vp.run_variance_pilot(con, s, "pol-run")
    return con, s, root, dates, result, read_vp(root, "pol-run")


def row(con, case, thr, policy="baseline", dates=None):
    cur = con.execute("SELECT * FROM res.vp_policy_all WHERE ticker = 'NIFTY' AND normalised_expiry = ? AND trade_date = ? AND volume_threshold = ? AND k0_policy = ?",
                      [CASE_EXPIRY[case], dates[case], thr, policy])
    names = [d[0] for d in cur.description]
    return dict(zip(names, cur.fetchone()))


def test_k0_policies_on_injected_cases_match_hand_references(policy_run):
    con, _, _, dates, _, _ = policy_run
    for thr in (10.0, 100.0):
        # case A: put K0 leg thin and priced 36, call leg fine
        b, t, y = (row(con, "A", thr, p, dates=dates) for p in ("baseline", "k0_two_leg", "k0_any_leg"))
        assert b["status"] == "ok" and b["k0_single_leg"] and b["k0_premium"] == 30.0 and not b["k0_leg_below_threshold"]
        for r in (t, y):
            assert r["status"] == "ok" and not r["k0_single_leg"] and r["k0_premium"] == 33.0 and r["k0_leg_below_threshold"] and "k0_leg_below_volume_threshold" in r["warnings"]
        assert b["variance"] == pytest.approx(ref(20000.0, strip_pts(thr, 30.0), 14)["var"], rel=1e-12)
        assert t["variance"] == y["variance"] == pytest.approx(ref(20000.0, strip_pts(thr, 33.0), 14)["var"], rel=1e-12)
        # case B: both K0 legs thin: baseline cannot form a K0 premium
        b, t, y = (row(con, "B", thr, p, dates=dates) for p in ("baseline", "k0_two_leg", "k0_any_leg"))
        assert (b["status"], b["failure_class"], b["failure_reason"]) == ("failed", "insufficient_data", "no_premium_at_k0")
        for r in (t, y):
            assert r["status"] == "ok" and r["k0_premium"] == 30.0 and not r["k0_single_leg"] and r["variance"] == pytest.approx(ref(20000.0, strip_pts(thr, 30.0), 14)["var"], rel=1e-12)
        # case C: K0 put close invalid: one usable leg
        b, t, y = (row(con, "C", thr, p, dates=dates) for p in ("baseline", "k0_two_leg", "k0_any_leg"))
        assert (t["status"], t["failure_reason"]) == ("failed", "no_two_leg_premium_at_k0")
        for r in (b, y):
            assert r["status"] == "ok" and r["k0_single_leg"] and r["k0_premium"] == 30.0 and r["variance"] == pytest.approx(ref(20000.0, strip_pts(thr, 30.0), 14)["var"], rel=1e-12)
    # threshold 0: K0 legs are already unfiltered, so any_leg equals baseline everywhere and two_leg differs only where a leg is missing
    for case in "ABC":
        b, y = row(con, case, 0.0, "baseline", dates=dates), row(con, case, 0.0, "k0_any_leg", dates=dates)
        assert (b["status"], b["variance"]) == (y["status"], y["variance"])
    assert row(con, "A", 0.0, "baseline", dates=dates)["k0_premium"] == 33.0 and row(con, "C", 0.0, "k0_two_leg", dates=dates)["failure_reason"] == "no_two_leg_premium_at_k0"


def test_paired_comparison_reports_eligible_common_gained_lost(policy_run):
    con, _, _, dates, _, out = policy_run
    ov = {(r["policy_a"], r["policy_b"], r["ticker"], r["maturity_role"], r["volume_threshold"]): r for r in out["VPX_policy_overview"]}
    r = ov[("baseline", "k0_two_leg", "NIFTY", "current", "10.0")]
    assert (int(r["n_gained"]), int(r["n_lost"])) == (1, 1)                                   # B gained, C lost
    assert int(r["n_common"]) == int(r["n_ok_a"]) - 1 == int(r["n_ok_b"]) - 1
    assert int(r["n_eligible"]) == con.execute("SELECT count(*) FROM res.vp_chain_results WHERE ticker = 'NIFTY' AND maturity_role = 'current' AND volume_threshold = 10 AND rate_scenario = 'base'").fetchone()[0]
    r = ov[("baseline", "k0_any_leg", "NIFTY", "current", "10.0")]
    assert (int(r["n_gained"]), int(r["n_lost"])) == (1, 0)
    r = ov[("k0_two_leg", "k0_any_leg", "NIFTY", "current", "10.0")]
    assert (int(r["n_gained"]), int(r["n_lost"])) == (1, 0)                                    # C: single leg only under any_leg
    # the largest paired difference on the common sample is case A (K0 premium 33 vs 30)
    expected = 100 * abs(ref(20000.0, strip_pts(10, 33.0), 14)["iv"] - ref(20000.0, strip_pts(10, 30.0), 14)["iv"])
    paired = [x for x in out["VPX_policy_paired"] if x["policy_a"] == "baseline" and x["policy_b"] == "k0_two_leg" and x["ticker"] == "NIFTY" and x["volume_threshold"] == "10.0"]
    assert max(float(x["max_abs_iv_diff_vol_pts"]) for x in paired if x["max_abs_iv_diff_vol_pts"]) == pytest.approx(expected, rel=1e-9)
    # BANKNIFTY has no injected case: policies are identical there
    for key, rr in ov.items():
        if key[2] == "BANKNIFTY":
            assert int(rr["n_gained"]) == int(rr["n_lost"]) == 0 and float(rr["median_abs_iv_diff_vol_pts"] or 0) == 0.0
    # transitions and single-leg tests are separate and explicit
    tr = [x for x in out["VPX_policy_transitions"] if x["policy"] == "k0_two_leg" and x["ticker"] == "NIFTY" and x["maturity_role"] == "current" and x["volume_threshold"] == "10.0"]
    assert any(x["baseline_reason"] == "no_premium_at_k0" and x["policy_status"] == "ok" and x["n_chains"] == "1" for x in tr)
    assert any(x["baseline_status"] == "ok" and x["policy_reason"] == "no_two_leg_premium_at_k0" and x["n_chains"] == "1" for x in tr)
    sl = [x for x in out["VPX_single_leg_k0"] if x["ticker"] == "NIFTY" and x["maturity_role"] == "current" and x["volume_threshold"] == "10.0"]
    assert len(sl) == 1 and sl[0]["n_single_leg_ok"] == "1" and sl[0]["n_baseline_ok_too"] == "1" and float(sl[0]["median_abs_iv_diff_vol_pts"]) == 0.0


def test_every_comparison_reports_a_consistent_comparable_sample(policy_run):
    _, _, _, _, _, out = policy_run
    def check(rows, a, b, common, gained, lost, elig):
        assert rows
        for r in rows:
            n_a, n_b, n_c = int(r[a]), int(r[b]), int(r[common])
            assert n_a == n_c + int(r[lost]) and n_b == n_c + int(r[gained]) and int(r[elig]) >= max(n_a, n_b) and int(r[elig]) >= n_c + int(r[gained]) + int(r[lost])
    check(out["VPX_policy_paired"], "n_ok_a", "n_ok_b", "n_common", "n_gained", "n_lost", "n_eligible")
    check(out["VPX_policy_overview"], "n_ok_a", "n_ok_b", "n_common", "n_gained", "n_lost", "n_eligible")
    check(out["VPX_threshold_paired"], "n_ok_a", "n_ok_b", "n_common", "n_gained", "n_lost", "n_eligible")
    check(out["VP_liquidity_sensitivity"], "n_ok_a", "n_ok_b", "n_ok_both", "n_gained_at_b", "n_ok_a_failed_b", "n_eligible")
    check(out["VP_rate_sensitivity"], "n_ok_base", "n_ok_scenario", "n_ok_both", "n_gained", "n_lost", "n_eligible")
    fd = out["VP_forward_diagnostic"]
    assert fd and all(int(r["n_eligible"]) >= int(r["n_ok_futures_forward"]) and int(r["n_ok_parity_forward"]) >= int(r["n_ok_with_parity_variance"]) for r in fd)


def test_gap_diagnostics_units_multiples_and_decomposition(policy_run):
    con, _, _, dates, _, out = policy_run
    r = row(con, "D", 10.0, "baseline", dates=dates)
    pts = strip_pts(10, 30.0, skip=(2,))                                                      # 19900 unlisted
    expected = ref(20000.0, pts, 14, normal=100.0)
    assert r["status"] == "ok" and r["variance"] == pytest.approx(expected["var"], rel=1e-12)
    assert (r["normal_strike_interval"], r["max_gap"], r["n_gaps_above_normal"]) == (100.0, 200.0, 1)
    assert r["max_gap_multiple"] == pytest.approx(2.0) and r["max_gap_pct"] == pytest.approx(200.0 / 20000.0)
    assert r["gap_excess_share_of_strip"] == pytest.approx(expected["excess"], rel=1e-12) and r["gap_excess_share_of_strip"] > 0
    assert r["max_gap_lower_moneyness"] == pytest.approx(19800.0 / 20000.0 - 1)
    clean = row(con, "A", 10.0, "baseline", dates=dates)
    assert clean["max_gap_multiple"] == pytest.approx(1.0) and clean["n_gaps_above_normal"] == 0 and clean["gap_excess_share_of_strip"] == pytest.approx(0.0, abs=1e-15)
    ex = [x for x in out["VPX_gap_examples"] if x["ticker"] == "NIFTY" and x["maturity_role"] == "current"]
    assert ex[0]["trade_date"] == str(dates["D"]) and float(ex[0]["max_gap_multiple"]) == pytest.approx(2.0) and ex[0]["iv_thr_10"] and ex[0]["iv_thr_1000"] == ""
    rows = [x for x in csv.DictReader(open(policy_run[2] / "research/audit/variance_pilot_pol-run/VP_gap_examples_strikes.csv", newline=""))
            if x["example_rank"] == "1" and x["ticker"] == "NIFTY" and x["maturity_role"] == "current"]
    assert [float(x["strike"]) for x in rows] == [p[0] for p in pts] and float(rows[0]["normal_strike_interval"]) == 100.0
    assert [float(x["delta_k"]) for x in rows] == expected["dk"] and max(float(x["dk_over_normal"]) for x in rows) == pytest.approx(2.0)
    gs = [x for x in out["VPX_gap_summary"] if x["k0_policy"] == "baseline" and x["ticker"] == "NIFTY" and x["volume_threshold"] == "10.0"]
    assert max(float(x["max_gap_multiple_max"]) for x in gs) == pytest.approx(2.0) and sum(int(x["n_with_any_gap_above_normal"]) for x in gs) == 1
    ge = [x for x in out["VPX_gap_effect"] if x["ticker"] == "NIFTY" and x["gap_bucket_b"] == "(1,2]x" and x["thr_b"] == "10.0"]
    assert ge and sum(int(x["n_common"]) for x in ge) >= 1                                    # the gap chain appears in its bucket in the threshold comparisons


def test_zero_volume_wings_are_quantified(policy_run):
    con, _, _, dates, _, out = policy_run
    r0, r1 = row(con, "E", 0.0, "baseline", dates=dates), row(con, "E", 1.0, "baseline", dates=dates)
    p0, p1 = strip_pts(0, 30.0, volumes=(0, 50, 500, 5000, 500, 50, 0)), strip_pts(1, 30.0, volumes=(0, 50, 500, 5000, 500, 50, 0))
    pts0 = [(F, q) for F, q in strip_pts(0, 30.0, volumes=(1, 50, 500, 5000, 500, 50, 1))]           # threshold 0 keeps every priced strike
    e0, e1 = ref(20000.0, pts0, 14), ref(20000.0, [(k, q) for k, q in pts0 if k not in (19700.0, 20300.0)], 14)
    assert r0["variance"] == pytest.approx(e0["var"], rel=1e-12) and r1["variance"] == pytest.approx(e1["var"], rel=1e-12)
    assert r0["n_zero_volume_strikes"] == 2 and r1["n_zero_volume_strikes"] == 0
    zero_share = sum(d / (k * k) * q for d, (k, q) in zip(e0["dk"], pts0) if k in (19700.0, 20300.0)) / e0["S"]
    assert r0["share_strip_zero_volume"] == pytest.approx(zero_share, rel=1e-12) and zero_share > 0
    assert r1["variance"] < r0["variance"]                                                     # dropping zero-volume wings lowers the estimate
    zv = [x for x in out["VPX_zero_volume_effect"] if x["ticker"] == "NIFTY"]
    assert zv and all(int(x["n_ok_at_0"]) >= int(x["n_common"]) for x in zv)


def test_independent_verification_covers_policies_and_catches_tampering(policy_run, tmp_path):
    con, s, root, _, result, out = policy_run
    summ = {r["check_name"]: r for r in out["VP_verification_summary"]}
    assert {"k0_selection", "atm_premium", "otm_side_counts", "endpoint_weights", "interior_weights", "forward_correction", "annualised_variance", "implied_volatility"} <= set(summ)
    assert all(r["passed"] == "True" for r in summ.values()) and result["verified_chain_scenarios"] > 1000
    assert int(summ["endpoint_weights"]["n_checked"]) > 0 and int(summ["strike_rows_vs_detail_csv"]["n_checked"]) > 0
    ver_rows = out["VP_verification"]
    assert {r["k0_policy"] for r in ver_rows} == {"baseline", "k0_two_leg", "k0_any_leg"} and all(r["all_ok"] == "True" for r in ver_rows)
    # tamper with a stored result: the independent reconstruction must object
    src = root / "research/audit/variance_pilot_pol-run"
    work = tmp_path / "w"
    shutil.copytree(src, work)
    con.execute("UPDATE res.vp_chain_results SET variance = variance * 1.01, iv = sqrt(variance * 1.01) WHERE status = 'ok' AND ticker = 'NIFTY' AND volume_threshold = 10 AND rate_scenario = 'base'")
    try:
        ver.write_verification(con, s, work)
    finally:
        pass
    bad = {r["check_name"]: int(r["n_violations"]) for r in csv.DictReader(open(work / "VP_verification_summary.csv", newline=""))}
    assert bad["annualised_variance"] > 0 and bad["implied_volatility"] > 0 and bad["k0_selection"] == 0
    assert any("annualised_variance" in f for f in vp.hard_failures(work))


def test_reconstruct_is_independent_of_the_estimator_module():
    src = open(ver.__file__, encoding="utf-8").read()
    assert "variance_strip" not in src and "estimate_strip" not in src and "parity_forward" not in src


def test_run_comparison_ignores_run_ids_and_detects_numeric_drift(policy_run, tmp_path):
    _, _, root, *_ = policy_run
    a = root / "research/audit/variance_pilot_pol-run"
    b = tmp_path / "variance_pilot_pol-run-2"
    shutil.copytree(a, b)
    (b / "VP_FINDINGS_DRAFT.md").write_text((b / "VP_FINDINGS_DRAFT.md").read_text().replace("pol-run", "pol-run-2"))
    res = {r["file"]: r["status"] for r in cmp_.compare_runs(a, b)}
    assert set(res.values()) == {"identical"}
    # numerically equal but not byte-identical
    f = b / "VP_status_summary.csv"
    rows = list(csv.reader(open(f, newline="")))
    rows[1][rows[0].index("ok_share")] = repr(float(rows[1][rows[0].index("ok_share")]) * (1 + 1e-14))
    csv.writer(open(f, "w", newline="")).writerows(rows)
    assert {r["file"]: r["status"] for r in cmp_.compare_runs(a, b)}["VP_status_summary.csv"] == "numerically_equal"
    # a real difference and a missing file
    rows[1][rows[0].index("ok_share")] = "0.123456"
    csv.writer(open(f, "w", newline="")).writerows(rows)
    (b / "VPX_policy_status.csv").unlink()
    got = {r["file"]: r for r in cmp_.compare_runs(a, b)}
    assert got["VP_status_summary.csv"]["status"] == "different" and "ok_share" in got["VP_status_summary.csv"]["first_mismatch"]
    assert got["VPX_policy_status.csv"]["status"] == "only_in_a"


def test_validation_includes_policy_invariants(policy_run):
    _, _, _, _, _, out = policy_run
    checks = {r["check_name"]: r for r in out["VP_validation"]}
    for name in ("policy_results_complete", "policy_unique_keys", "k0_any_leg_equals_baseline_at_threshold_zero", "policies_identical_when_both_k0_legs_pass_the_baseline_filter",
                 "any_leg_structurally_covers_baseline", "two_leg_success_equals_any_leg"):
        assert checks[name]["passed"] == "True" and int(checks[name]["n_checked"]) > 0, name


def test_normal_interval_is_the_modal_listed_gap_inside_the_band_not_the_minimum():
    import numpy as np
    k = np.array([19700, 19800, 19850, 19900, 20000, 20100, 20200, 20300, 24000, 30000.0])
    assert vp.normal_interval(k, 20000.0, 0.10) == 100.0                  # gaps 100x5, 50x2 inside +/-10%; 24000 and 30000 are outside; the minimum (50) would be wrong
    assert vp.normal_interval(np.array([100.0, 200.0, 250.0]), 200.0, 0.5) == 50.0        # tie between 100 and 50 -> the smaller
    assert math.isnan(vp.normal_interval(np.array([100.0]), 100.0, 0.1))
    assert vp.normal_interval(np.array([100.0, 300.0]), 20000.0, 0.1) == 200.0           # fewer than two strikes in the band: falls back to all listed strikes


def test_gap_metrics_decompose_the_strip_sum_without_changing_it():
    import numpy as np
    from embr.volatility.variance_strip import estimate_strip
    nan = np.nan
    res = estimate_strip(np.array([80.0, 90.0, 100.0, 120.0, 130.0]), np.array([1.0, 2.0, 3.0, nan, nan]), np.array([nan, nan, 3.0, 2.0, 1.0]), 100.0, 0.0, 1.0)
    g = vp.gap_metrics(res, 10.0)
    assert g["max_gap_multiple"] == pytest.approx(2.0) and g["n_gaps_above_normal"] == 1
    pts = [(80, 1.0), (90, 2.0), (100, 3.0), (120, 2.0), (130, 1.0)]
    capped = sum(min(d, 10.0) / (k * k) * q for d, (k, q) in zip(res.delta_k, pts))
    assert g["gap_excess_share_of_strip"] == pytest.approx((res.strip_sum - capped) / res.strip_sum, rel=1e-14) and 0 < g["gap_excess_share_of_strip"] < 1
    assert math.isnan(vp.gap_metrics(res, math.nan)["max_gap_multiple"])
