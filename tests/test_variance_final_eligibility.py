import csv
import subprocess  # noqa: F401
from collections import Counter

import pytest

from embr.research import variance_final_eligibility as fe
from embr.research import variance_pilot_eligibility_v2 as v2
from embr.research.variance_pilot_review import PilotReviewError
from embr.volatility.variance_eligibility import classify, k0_exclusion

from .test_variance_policies import policy_run  # noqa: F401


@pytest.mark.parametrize("legs,expected", [
    ((5, 3, 6, 4), ""),
    ((5, 1, 6, 1), ""),                                     # exactly one contract counts as traded
    ((5, 3, 6, 0), "k0_call_below_min_volume"),
    ((5, 0, 6, 4), "k0_put_below_min_volume"),
    ((5, None, 6, 0), "k0_both_below_min_volume"),          # positive premiums, zero or missing volume
    ((None, 3, 6, 4), "k0_missing_put"),
    ((5, 3, 0, 4), "k0_missing_call"),
    ((None, None, None, None), "k0_missing_both_legs"),
])
def test_k0_rule(legs, expected):
    assert k0_exclusion(*legs, 1) == expected


def test_status_is_lowercase_and_reasons_stay_separate():
    assert classify(0.1, "ok", None, "")["eligible"] and not classify(0.1, "OK", None, "")["eligible"]
    assert classify(0.0, "failed", "nonpositive_maturity", "")["exclusion_reason"] == "nonpositive_maturity"
    both = classify(0.1, "failed", "missing_put_wing", "k0_call_below_min_volume")
    assert both["exclusion_reason"] == "estimator:missing_put_wing" and both["all_reasons"].endswith("|k0_call_below_min_volume")
    assert classify(0.1, "ok", None, "k0_missing_put")["exclusion_reason"] == "k0_missing_put"


def test_named_banknifty_k0_call_is_excluded():
    assert k0_exclusion(1600.0, 100, 3466.70, 0, 1) == "k0_call_below_min_volume"


@pytest.fixture(scope="module")
def reviewed(policy_run):  # noqa: F811
    con, s, *_ = policy_run
    snap = lambda: con.execute("SELECT count(*), sum(variance) FROM res.vp_policy_results").fetchone()
    before = snap()
    out = fe.review_final_eligibility(con, s, "pol-run")
    read = lambda n: list(csv.DictReader(open(f"{out['out_dir']}/{n}.csv", newline="", encoding="utf-8")))
    assert snap() == before
    return con, s, out, read


def test_preserves_results_and_reconciles(reviewed):
    con, _, _, read = reviewed
    chains = read("VPF_chain_eligibility")
    want = Counter((t, str(d), str(x), float(w), st, f or "") for t, d, x, w, st, f in con.execute(
        "SELECT ticker, trade_date, normalised_expiry, volume_threshold, status, failure_reason FROM res.vp_policy_results "
        "WHERE k0_policy = 'k0_two_leg' AND volume_threshold IN (1, 10, 100)").fetchall())
    assert Counter((r["ticker"], r["trade_date"], r["normalised_expiry"], float(r["volume_threshold"]), r["estimator_status"], r["failure_reason"]) for r in chains) == want
    assert all(r["passed"] == "True" for r in read("VPF_reconciliation"))
    expiry = [r for r in chains if r["dte_sessions"] and float(r["dte_sessions"]) == 0]
    assert expiry and all(r["exclusion_reason"] == "nonpositive_maturity" and r["eligible"] == "False" for r in expiry)
    assert {(r["ticker"], r["maturity_role"], r["population"]) for r in chains} >= {("NIFTY", "current", "primary"), ("NIFTY", "next", "conditional_secondary")}


def test_universe_matches_v2_rule_and_k0_is_independent_of_wings(reviewed):
    con, s, _, read = reviewed
    _, _, records = v2.build(con, s, v2.load_config(s))
    want = {cid for cid, r in records["w10|k0_both_traded"].items() if r["eligible"]}
    got = {(r["ticker"], r["trade_date"], r["normalised_expiry"]) for r in read("VPF_eligible_universe")}
    assert got == want and got
    k0 = {}
    for r in read("VPF_chain_eligibility"):
        k0.setdefault((r["ticker"], r["trade_date"], r["normalised_expiry"]), set()).add(r["k0_eligible"])
    assert all(len(v) == 1 for v in k0.values())


def test_deterministic_and_rejects_changed_tables(reviewed):
    con, s, _, read = reviewed
    first = read("VPF_fingerprint")
    fe.review_final_eligibility(con, s, "pol-run")
    assert read("VPF_fingerprint") == first
    con.execute("BEGIN")
    try:
        con.execute("UPDATE res.vp_chain_results SET variance = variance * 1.001 WHERE status = 'ok'")
        with pytest.raises(PilotReviewError, match="different run"):
            fe.review_final_eligibility(con, s, "pol-run")
    finally:
        con.execute("ROLLBACK")


def test_reconciliation_sql_agrees_with_v2_and_lists_thin_k0_legs(reviewed):
    con, s, *_ = reviewed
    v2.review_eligibility_v2(con, s, "pol-run")
    sql = (s.root / "sql" / "07_variance_pilot" / "40_reconcile_eligibility.sql")
    if not sql.is_file():
        from pathlib import Path
        sql = Path(__file__).resolve().parents[1] / "sql" / "07_variance_pilot" / "40_reconcile_eligibility.sql"
    text = sql.read_text(encoding="utf-8").replace("research/audit/variance_pilot_RUN_ID", (s.path("audit_dir") / "variance_pilot_pol-run").as_posix())
    text = text.replace("p.ticker = 'BANKNIFTY'", "p.ticker = 'NIFTY'")
    con.execute("BEGIN")
    try:
        day = con.execute("SELECT ticker, trade_date, normalised_expiry, k0 FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' AND volume_threshold = 10 "
                          "AND ticker = 'NIFTY' AND maturity_role = 'next' AND status = 'ok' ORDER BY ALL LIMIT 1").fetchone()
        assert con.execute(text).fetchall() == []
        con.execute("UPDATE res.va_obs SET volume = 3 WHERE ticker = ? AND trade_date = ? AND normalised_expiry = ? AND strike = ? AND option_type = 'CE'", list(day))
        rows = con.execute(text).fetchall()
    finally:
        con.execute("ROLLBACK")
    assert [r[0] for r in rows] == ["eligible_with_a_k0_leg_of_1_to_9_contracts"]
