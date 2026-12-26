import csv
import math

import pytest

from embr.research import variance_pilot_stress as st

from .test_variance_policies import policy_run  # noqa: F401


def strike(k, dk, q=1.0):
    return dict(strike=k, delta_k=dk, contribution=dk / k ** 2 * q)


def test_gap_split_separates_listing_from_exclusion():
    listed = [100.0, 110.0, 120.0, 170.0]           # 120 -> 170 is how the exchange lists it
    rows = [strike(100.0, 20.0), strike(120.0, 35.0), strike(170.0, 50.0)]      # 110 listed but unused
    total = sum(r["contribution"] for r in rows)
    listing, excluded = st.gap_split(rows, listed, 10.0)
    # listed spacing: 100 -> 10, 120 -> 30, 170 -> 50
    assert listing == pytest.approx((0 / 100 ** 2 + 20 / 120 ** 2 + 40 / 170 ** 2) / total)
    assert excluded == pytest.approx((10 / 100 ** 2 + 5 / 120 ** 2 + 0) / total)


def test_trailing_vol_is_backward_looking_and_never_spans_contracts():
    rows = [("N", i, "a", 100.0 * (1.01 if i % 2 else 1.0)) for i in range(30)]
    base = st.trailing_vol(rows)
    later = st.trailing_vol(rows + [("N", 30, "a", 500.0)])
    assert all(later[k] == v for k, v in base.items()) and min(i for _, i in base) == st.MIN_RETURNS
    assert st.trailing_vol([("N", i, str(i), 100.0 + i) for i in range(30)]) == {}


def test_review_outputs_are_consistent(policy_run):  # noqa: F811
    con, s, *_ = policy_run
    out = st.review_stress(con, s, "pol-run")
    read = lambda n: list(csv.DictReader(open(f"{out['out_dir']}/{n}.csv", newline="", encoding="utf-8")))
    for r in read("VPS_chain_gap_source"):
        assert math.isclose(float(r["listing_gap_share"]) + float(r["excluded_gap_share"]), float(r["gap_excess_share"]), abs_tol=1e-9)
    rows = [r for r in read("VPS_retention_by_regime") if r["regime"] == "ALL" and r["filter"] == "all_successful"]
    n = con.execute("SELECT count(*) FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' AND status = 'ok' AND volume_threshold IN (1, 10, 100)").fetchone()[0]
    assert rows and sum(int(r["n_pass"]) for r in rows) == n
    assert all(int(r["n_success"]) <= int(r["n_eligible"]) for r in rows)
