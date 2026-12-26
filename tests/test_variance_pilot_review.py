"""Read-only pilot review: blocks checked against plain-Python recomputation and the hand-built K0 cases."""
import csv
import math
import statistics

import pytest

from embr.research import variance_pilot_review as review

from .test_variance_policies import policy_run  # noqa: F401  (fixture: crafted chains A-E)


@pytest.fixture(scope="module")
def reviewed(policy_run):  # noqa: F811
    con, s, root, dates, _, _ = policy_run
    out = review.review_run(con, s, "pol-run")
    read = lambda n: list(csv.DictReader(open(f"{out['out_dir']}/{n}.csv", newline="", encoding="utf-8")))
    return con, s, read


def outcomes(con, policy):
    table = "res.vp_chain_results" if policy == "baseline" else "res.vp_policy_results"
    where = "rate_scenario = 'base'" if policy == "baseline" else f"k0_policy = '{policy}'"
    rows = con.execute(f"SELECT ticker, trade_date, normalised_expiry, volume_threshold, status, iv, k0_single_leg, maturity_role, dte_group FROM {table} WHERE {where}").fetchall()
    return {r[:4]: r[4:] for r in rows}


def test_k0_change_split_matches_recomputation(reviewed):
    con, _, read = reviewed
    base, two = outcomes(con, "baseline"), outcomes(con, "k0_two_leg")
    groups = {}
    for k, (st, iv, single, role, _) in base.items():
        if st == "ok" and two[k][0] == "ok":
            label = "baseline_used_one_k0_leg" if single else "baseline_used_both_k0_legs"
            groups.setdefault((k[0], role, k[3], label), []).append(two[k][1] - iv)
    rows = read("VPR_k0_common_change")
    assert len(rows) == len(groups)
    for r in rows:
        d = groups[(r["ticker"], r["maturity_role"], float(r["volume_threshold"]), r["baseline_k0"])]
        assert int(r["n_common"]) == len(d)
        assert int(r["n_identical"]) == sum(abs(x) <= 1e-12 for x in d)
        assert math.isclose(float(r["median_iv_diff_vol_pts"]), 100 * statistics.median(d), abs_tol=1e-9)
        assert math.isclose(float(r["max_abs_iv_diff_vol_pts"]), 100 * max(map(abs, d)), abs_tol=1e-9)
        if r["baseline_k0"] == "baseline_used_both_k0_legs":
            assert int(r["n_identical"]) == len(d)          # identical by construction
    changed = [r for r in rows if r["baseline_k0"] == "baseline_used_one_k0_leg" and float(r["max_abs_iv_diff_vol_pts"]) > 0]
    assert changed                                          # injected case A


def test_recovered_and_common_counts(reviewed):
    con, _, read = reviewed
    base, two = outcomes(con, "baseline"), outcomes(con, "k0_two_leg")
    want = {}
    for k, v in two.items():
        if v[0] == "ok":
            g = (k[0], v[3], v[4], k[3], "common" if base[k][0] == "ok" else "recovered")
            want.setdefault(g, []).append(v[1])
    got = {(r["ticker"], r["maturity_role"], r["dte_group"], float(r["volume_threshold"]), r["cohort"]): r for r in read("VPR_recovered_quality")}
    assert set(got) == set(want) and any(g[4] == "recovered" for g in want)      # injected case B
    for g, ivs in want.items():
        assert int(got[g]["n_chains"]) == len(ivs)
        assert math.isclose(float(got[g]["iv_median"]), 100 * statistics.median(ivs), rel_tol=1e-9)


def test_continuity_counts_consecutive_sessions_only(reviewed):
    con, _, read = reviewed
    base, two = outcomes(con, "baseline"), outcomes(con, "k0_two_leg")
    idx = dict(con.execute("SELECT trade_date, session_idx FROM res.va_calendar").fetchall())
    series = {}
    for k, v in two.items():
        if v[0] == "ok":
            series.setdefault((k[0], k[2], k[3]), []).append((k[1], base[k][0] != "ok", v))
    want = {}
    for key, lst in series.items():
        lst.sort(key=lambda x: x[0])
        for (d0, r0, _), (d1, r1, v) in zip(lst, lst[1:]):
            if idx[d1] - idx[d0] == 1:
                kind = "recovered_to_recovered" if r0 and r1 else "mixed" if r0 or r1 else "common_to_common"
                g = (key[0], v[3], v[4], key[2], kind)
                want[g] = want.get(g, 0) + 1
    got = {(r["ticker"], r["maturity_role"], r["dte_group"], float(r["volume_threshold"]), r["pair_type"]): int(r["n_changes"]) for r in read("VPR_recovered_continuity")}
    assert got == want and any(g[4] == "mixed" for g in got)


def test_threshold_blocks_use_one_three_way_common_sample(reviewed):
    con, _, read = reviewed
    two = outcomes(con, "k0_two_leg")
    chains = {k[:3] for k in two}
    common = [c for c in chains if all(two[(*c, t)][0] == "ok" for t in (1.0, 10.0, 100.0))]
    assert 0 < len(common) < len(chains)
    for t in (1, 10, 100):
        assert sum(int(r["n_common_all_three"]) for r in read("VPR_threshold_common") if float(r["volume_threshold"]) == t) == len(common)
    diffs = {}
    for c in common:
        v = two[(*c, 1.0)]
        diffs.setdefault((c[0], v[3], v[4]), []).append(two[(*c, 100.0)][1] - two[(*c, 1.0)][1])
    rows = [r for r in read("VPR_threshold_tails") if (r["thr_a"], r["thr_b"]) == ("1", "100")]
    assert len(rows) == len(diffs)
    for r in rows:
        d = diffs[(r["ticker"], r["maturity_role"], r["dte_group"])]
        assert int(r["n_common"]) == len(d)
        assert math.isclose(float(r["max_abs_iv_diff_vol_pts"]), 100 * max(map(abs, d)), abs_tol=1e-9)
        assert int(r["n_abs_over_1_vol_pt"]) == sum(abs(x) > 0.01 for x in d)


def test_verification_coverage_and_stale_tables_are_rejected(reviewed):
    con, s, read = reviewed
    cov = read("VPR_verification_coverage")
    total = sum(int(r["n_reconstructed"]) for r in cov)
    with open(s.path("audit_dir") / "variance_pilot_pol-run" / "VP_verification.csv", newline="", encoding="utf-8") as fh:
        assert total == len(list(csv.DictReader(fh)))
    assert total == sum(int(r["n_all_checks_ok"]) for r in cov)
    assert {r["k0_policy"] for r in cov} == {"baseline", "k0_two_leg", "k0_any_leg"}
    con.execute("BEGIN")
    try:
        con.execute("UPDATE res.vp_chain_results SET variance = variance * 1.001 WHERE status = 'ok'")
        with pytest.raises(review.PilotReviewError, match="different run"):
            review.review_run(con, s, "pol-run")
    finally:
        con.execute("ROLLBACK")
