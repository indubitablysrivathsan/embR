"""Eligibility review against stored results and hand-checkable cases on the crafted chains."""
import csv
import math

import pytest

from embr.research import variance_pilot_eligibility as el
from embr.research.variance_pilot_review import PilotReviewError

from .test_variance_policies import CASE_EXPIRY, policy_run  # noqa: F401  (fixture: crafted chains A-E)


@pytest.fixture(scope="module")
def reviewed(policy_run):  # noqa: F811
    con, s, root, dates, _, _ = policy_run
    real = el.load_config
    mp = pytest.MonkeyPatch()                       # the crafted recovered chains are NIFTY, not the configured BANKNIFTY group
    mp.setattr(el, "load_config", lambda st: {**real(st), "example_groups": [[t, w] for t in ("NIFTY", "BANKNIFTY") for w in ("current", "next")]})
    before = con.execute("SELECT sum(variance), count(*) FROM res.vp_policy_results").fetchone()
    out = el.review_eligibility(con, s, "pol-run")
    assert con.execute("SELECT sum(variance), count(*) FROM res.vp_policy_results").fetchone() == before
    mp.undo()
    read = lambda n: list(csv.DictReader(open(f"{out['out_dir']}/{n}.csv", newline="", encoding="utf-8")))
    return con, s, dates, read


def test_all_successful_equals_stored_results_and_cohorts_add_up(reviewed):
    con, _, _, read = reviewed
    stored = {(t, w, float(v)): n for t, w, v, n in con.execute(
        "SELECT ticker, maturity_role, volume_threshold, count(*) FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' AND status = 'ok' "
        "AND volume_threshold IN (1, 10, 100) GROUP BY ALL").fetchall()}
    rows = [r for r in read("VPE_summary") if r["filter"] == "all_successful" and r["dte_group"] == "ALL"]
    got = {(r["ticker"], r["maturity_role"], float(r["volume_threshold"]), r["cohort"]): int(r["n_pass"]) for r in rows}
    assert {k[:3]: v for k, v in got.items() if k[3] == "all"} == stored
    for k, n in stored.items():
        assert got[(*k, "baseline_ok")] + got[(*k, "recovered")] == n


def test_column_based_filters_match_an_independent_count(reviewed):
    con, _, _, read = reviewed
    cases = {"min_put_strikes=3": "n_put_strikes >= 3", "max_gap_multiple=2": "max_gap_multiple <= 2 + 1e-9", "max_gap_excess_share=0.1": "gap_excess_share_of_strip <= 0.1 + 1e-9",
             "min_call_reach=0.03": "call_highest_moneyness >= 0.03 - 1e-9"}
    rows = read("VPE_summary")
    for name, where in cases.items():
        want = con.execute(f"SELECT count(*) FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' AND status = 'ok' AND volume_threshold = 10 AND ({where})").fetchone()[0]
        got = sum(int(r["n_pass"]) for r in rows if r["filter"] == name and r["cohort"] == "all" and r["dte_group"] == "ALL" and float(r["volume_threshold"]) == 10)
        assert got == want, name


def test_strike_contributions_stale_exposure_and_examples(reviewed):
    _, _, _, read = reviewed
    chains = {(r["ticker"], r["trade_date"], r["normalised_expiry"], r["volume_threshold"]): r for r in read("VPE_chain_metrics")}
    for r in chains.values():
        assert 0 <= float(r["stale_contribution"]) <= float(r["unchanged_contribution"]) + 1e-12 <= 1 + 1e-9
    strikes = read("VPE_example_strikes")
    examples = read("VPE_example_chains")
    assert examples and strikes
    for ex in examples:
        mine = [x for x in strikes if all(x[c] == ex[c] for c in ("ticker", "trade_date", "normalised_expiry", "volume_threshold"))]
        assert len(mine) == int(float(ex["n_strikes"]))
        assert math.isclose(sum(float(x["share_of_strip"]) for x in mine), 1.0, rel_tol=1e-9)
        total = sum(float(x["contribution"]) for x in mine)
        assert math.isclose(sum(float(x["gap_excess_contribution"]) for x in mine) / total, float(ex["gap_excess_share"]), abs_tol=1e-9)


def test_passes_boundaries_and_unmeasurable_values():
    m = dict(n_put=3.0, gap_multiple=10.0, stale_contribution=math.nan)
    assert el.passes(m, "min_put_strikes", 3) and not el.passes(m, "min_put_strikes", 4)
    assert el.passes(m, "max_gap_multiple", 10) and not el.passes(m, "max_gap_multiple", 9)
    assert not el.passes(m, "max_stale_contribution", 1.0)


def test_reconstruction_disagreement_is_a_hard_failure(reviewed, monkeypatch):
    con, s, _, _ = reviewed
    real = el.reconstruct

    def wrong(*a):
        out = real(*a)
        if out["status"] == "ok":
            out["var"] *= 1.001
        return out

    monkeypatch.setattr(el, "reconstruct", wrong)
    with pytest.raises(PilotReviewError, match="disagrees"):
        el.review_eligibility(con, s, "pol-run")


def test_stale_needs_zero_volume_but_unchanged_close_does_not():
    import numpy as np
    from embr.volatility.variance_strip import estimate_strip
    k = [90.0, 100.0, 110.0]
    res = estimate_strip(k, [1.0, 3.0, math.nan], [math.nan, 3.0, 1.0], 100.0, 0.06, 0.1)
    ch = dict(strikes=np.array(k), normal_interval=10.0, put_vol=np.array([5.0, 5, 5]), call_vol=np.array([5.0, 5, 5]))
    rows = el.strike_table(ch, res, {(90.0, "PE"): True}, "CE", "PE")
    assert [r["unchanged_close"] for r in rows] == [True, False, False] and not any(r["stale_like"] for r in rows)
    m = el.chain_metrics(ch, res, dict(max_gap_multiple=1, max_gap_pct=.1, max_gap=10, gap_excess_share_of_strip=0, stale_share=0,
                                       put_lowest_moneyness=-.1, call_highest_moneyness=.1), rows)
    assert m["stale_contribution"] == 0 and m["unchanged_contribution"] == pytest.approx(rows[0]["contribution"] / res.strip_sum)
