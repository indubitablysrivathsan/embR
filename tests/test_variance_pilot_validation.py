import csv
import math

import pytest

from embr.research import variance_pilot_validation as va

from .test_variance_policies import policy_run  # noqa: F401


def x(k, side, q, F=100.0):
    return dict(strike=k, side=side, premium=q, moneyness=k / F - 1)


FULL = [x(80, "put", 0.5), x(90, "put", 1.5), x(95, "put", 2.5), x(100, "k0", 4.0), x(105, "call", 2.4), x(110, "call", 1.4), x(120, "call", 0.4)]


def test_interior_mask_keeps_ends_and_k0_and_follows_the_donor():
    donor = [x(91, "put", 1), x(100, "k0", 1), x(121, "call", 1)]
    assert [s["strike"] for s in va.interior_mask(FULL, donor)] == [80, 90, 100, 120]
    assert va.interior_mask(FULL, FULL) == FULL


def test_reestimate_on_all_strikes_matches_the_formula():
    res = va.reestimate(FULL, 100.0, 0.06, 0.1)
    k = [s["strike"] for s in FULL]
    dk = [k[1] - k[0]] + [(k[i + 1] - k[i - 1]) / 2 for i in range(1, len(k) - 1)] + [k[-1] - k[-2]]
    strip = sum(d / s["strike"] ** 2 * s["premium"] for d, s in zip(dk, FULL))
    assert res.variance == pytest.approx(2 * math.exp(0.006) / 0.1 * strip, rel=1e-12)


def test_vix_picks_one_expiry_nearest_thirty_days_and_changes_need_the_same_expiry():
    def r(date, exp, iv, thr=1.0):
        return dict(ticker="NIFTY", trade_date=date, normalised_expiry=exp, iv=iv, volume_threshold=thr)
    recs = [r("d1", "a", 0.20), r("d1", "b", 0.30), r("d2", "a", 0.21), r("d3", "b", 0.25)]
    days = {("NIFTY", "d1", "a"): 31, ("NIFTY", "d1", "b"): 36, ("NIFTY", "d2", "a"): 30, ("NIFTY", "d3", "b"): 33}
    summary, daily = va.vix_comparison(recs, {"d1": 18.0, "d2": 18.5, "d3": 22.0}, days, {}, {"d1": 1, "d2": 2, "d3": 3}, {})
    assert [(d["normalised_expiry"], round(d["diff"], 6)) for d in daily] == [("a", 2.0), ("a", 2.5), ("b", 3.0)]
    row = next(s for s in summary if s[:3] == [1.0, "ALL", "all"])
    assert row[3] == 3 and row[4] == pytest.approx(2.5) and row[10] == 1 and row[12] == 1.0


def test_review_runs_read_only_and_matched_counts_agree(policy_run):  # noqa: F811
    con, s, *_ = policy_run
    con.execute("BEGIN")
    try:
        con.execute("INSERT INTO canon.idx_eod SELECT 'INDIAVIX', trade_date, 16 FROM (SELECT DISTINCT trade_date FROM canon.idx_eod)")
        out = va.review_validation(con, s, "pol-run")
    finally:
        con.execute("ROLLBACK")
    rows = list(csv.DictReader(open(f"{out['out_dir']}/VPV_matched_1_vs_10.csv", newline="", encoding="utf-8")))
    n = con.execute("""SELECT count(*) FROM res.vp_policy_results a JOIN res.vp_policy_results b USING (ticker, trade_date, normalised_expiry, k0_policy)
                       WHERE k0_policy = 'k0_two_leg' AND a.volume_threshold = 1 AND b.volume_threshold = 10 AND a.status = 'ok' AND b.status = 'ok'""").fetchone()[0]
    assert sum(int(r["n_matched"]) for r in rows if r["regime"] == "ALL") == n
    assert out["vix_days"] > 0 and out["note"] == ""
