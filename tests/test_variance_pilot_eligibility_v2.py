"""Regression cases and edge cases for the eligibility layer. Values marked REAL were reported from the local database; all other quotes are synthetic filler."""
import csv
import math

import numpy as np
import pytest

from embr.config import load_settings
from embr.research import variance_pilot as vp
from embr.research import variance_pilot_eligibility as el
from embr.research import variance_pilot_eligibility_v2 as v2

from .test_variance_policies import policy_run  # noqa: F401


def chain(quotes, forward, days):
    """quotes: (strike, type, close, volume[, prev_close]). Goes through the pilot's own chain preparation."""
    quotes = sorted(quotes, key=lambda q: (q[0], q[1]))
    n = len(quotes)
    col = lambda v: np.full(n, v, dtype=object if isinstance(v, str) else float)
    a = dict(strike=np.array([q[0] for q in quotes], float), option_type=np.array([q[1] for q in quotes], object), close=np.array([q[2] for q in quotes], float),
             volume=np.array([q[3] for q in quotes], float), prev_close=np.array([q[4] if len(q) > 4 else math.nan for q in quotes]), prev_gap_sessions=col(1.0),
             F=col(forward), dte_calendar_days=col(float(days)), dte_sessions=col(float(days)), ticker=col("T"), win=col("next"))
    d = np.full(n, np.datetime64("2020-01-01", "D"))
    a.update(trade_date=d, normalised_expiry=d, cycle_current_expiry=d, cycle_next_expiry=d)
    return vp.prepare_chain(a, 0, n, "CE", "PE")


def run(ch, thr):
    cfg = load_settings().variance_pilot
    row, res = vp.evaluate(ch, thr, 0.06, 0.06, 0, cfg, "k0_two_leg")
    return row, res, el.strike_table(ch, res, {}, "CE", "PE") if res.n_strikes else []


# Case A: REAL strikes 16000 PE, 19000 both legs, 30000 CE (volume >= 10). Filler strikes trade fewer than 10 contracts.
CASE_A = [(16000, "PE", 801.0, 50), (17000, "PE", 900.0, 5), (18000, "PE", 1100.0, 3), (19000, "PE", 1600.0, 100), (19000, "CE", 3466.70, 0, 3466.70),
          (20000, "CE", 900.0, 4), (21000, "CE", 600.0, 2), (30000, "CE", 66.0, 20)]


def test_case_a_k0_gets_the_enlarged_weight_and_is_flagged_independently_of_wings():
    ch = chain(CASE_A, 19032.80, 43)
    loose, _, s1 = run(ch, 1)
    row, res, s10 = run(ch, 10)
    assert list(res.strikes) == [16000, 19000, 30000] and list(res.delta_k) == [3000, 7000, 11000]
    assert [x["share_of_strip"] for x in s10] == pytest.approx([0.1583, 0.8282, 0.0136], abs=1e-4)          # REAL shares
    assert 100 * row["iv"] == pytest.approx(100.703, abs=0.02)                                             # REAL iv
    assert next(x for x in s10 if x["side"] == "k0")["delta_k"] > next(x for x in s1 if x["side"] == "k0")["delta_k"]
    f = v2.k0_flags((1600.0, 100, 1500.0, 1), (3466.70, 0, 3466.70, 1), 19032.80, 19000, 0.06, 43 / 365)
    assert f["call_volume"] == 0 and f["call_unchanged"] and f["parity_gap_pct"] == pytest.approx(abs(3466.70 - 1600.0 - math.exp(-0.06 * 43 / 365) * 32.8) / 19032.80)
    assert v2.k0_reason("k0_both_traded", f) == "k0_call_untraded" and v2.k0_reason("k0_two_leg", f) == ""
    assert v2.k0_reason("k0_at_least_one_traded", f) == ""          # this rule does NOT remove case A while the put traded


def test_case_b_removing_two_wings_recomputes_endpoint_weights():
    quotes = [(2700, "PE", 0.40, 2), (4400, "PE", 0.30, 6), (5000, "PE", 0.50, 40), (7900, "PE", 3.0, 500), (8100, "PE", 20.0, 900), (8100, "CE", 60.0, 900),
              (8200, "CE", 15.0, 800), (8400, "CE", 1.0, 300)]                                               # 2700 and 4400 rows are REAL
    ch = chain(quotes, 8136.05, 2)
    r1, loose, s1 = run(ch, 1)
    r10, strict, s10 = run(ch, 10)
    assert list(loose.delta_k[:2]) == [1700, 1150]                                                          # REAL weights
    assert [k for k in strict.strikes if k < 5000] == [] and strict.delta_k[0] == 7900 - 5000               # endpoint recomputed
    assert strict.delta_k[1] == (8100 - 5000) / 2                                                           # interior recomputed
    assert r10["iv"] < r1["iv"]
    for res, rows in ((loose, s1), (strict, s10)):
        assert sum(x["share_of_strip"] for x in rows) == pytest.approx(1.0)
        assert list(res.weight) == pytest.approx(list(res.delta_k / res.strikes ** 2))


@pytest.mark.parametrize("put_vol,call_vol,expected", [
    (5, 0, {"k0_two_leg": "", "k0_at_least_one_traded": "", "k0_both_traded": "k0_call_untraded", "k0_both_vol10": "k0_leg_below_10"}),
    (0, 0, {"k0_two_leg": "", "k0_at_least_one_traded": "k0_both_untraded", "k0_both_traded": "k0_both_untraded", "k0_both_vol10": "k0_leg_below_10"}),
    (10, 10, {r: "" for r in v2.K0_RULES}),
    (10, 5, {"k0_two_leg": "", "k0_at_least_one_traded": "", "k0_both_traded": "", "k0_both_vol10": "k0_leg_below_10"}),
])
def test_k0_rules(put_vol, call_vol, expected):
    f = v2.k0_flags((5.0, put_vol, 5.0, 1), (6.0, call_vol, 7.0, 1), 101.0, 100.0, 0.06, 0.1)
    assert {r: v2.k0_reason(r, f) for r in v2.K0_RULES} == expected
    assert f["put_unchanged"] and not f["call_unchanged"]          # unchanged close is reported even when the leg traded


def test_missing_leg_empty_wing_sparse_chain_and_far_tail():
    assert v2.k0_reason("k0_two_leg", v2.k0_flags(None, (6.0, 1, 5, 1), 101.0, 100.0, 0.06, 0.1)) == "k0_missing_leg"
    assert run(chain([(100, "PE", 2, 5), (100, "CE", 3, 5), (110, "CE", 1, 5)], 101.0, 30), 1)[1].failure_reason == "missing_put_wing"
    row, res, strikes = run(chain([(50, "PE", 0.05, 5), (99, "PE", 2, 5), (100, "PE", 2.5, 5), (100, "CE", 3, 5), (110, "CE", 1, 5)], 101.0, 30), 1)
    base = dict(ok=True, reason=None, iv=row["iv"])
    args = (strikes, {}, 101.0, 0.06, 30 / 365, 1.0)
    capped = v2.apply_policy("cap", 0.10, base, *args)
    assert capped["eligible"] and capped["n_put"] == 1 and capped["iv"] < row["iv"]
    assert v2.apply_policy("min", 2, base, *args)["reason"] == "min_count:call"                              # two puts, one call
    assert v2.apply_policy("min", 3, base, *args)["reason"] == "min_count:put+call"
    assert v2.apply_policy("cap", 0.01, base, *args)["reason"] == "cap:missing_put_wing"          # put wing is checked first
    ref = v2.apply_policy("reference", None, base, *args)
    assert ref["excess_share"] == pytest.approx(row["gap_excess_share_of_strip"]) and ref["far30_share"] > 0


def test_review_is_read_only_deterministic_and_consistent(policy_run):  # noqa: F811
    con, s, *_ = policy_run
    snap = lambda: con.execute("SELECT count(*), sum(variance) FROM res.vp_policy_results").fetchone()
    before = snap()
    out = v2.review_eligibility_v2(con, s, "pol-run")
    read = lambda n: list(csv.DictReader(open(f"{out['out_dir']}/{n}.csv", newline="", encoding="utf-8")))
    first = read("VPE2_fingerprint")
    assert v2.review_eligibility_v2(con, s, "pol-run")["out_dir"] == out["out_dir"] and read("VPE2_fingerprint") == first and snap() == before
    k0 = [r for r in read("VPE2_k0_eligibility") if r["segment"] == "ALL"]
    assert all(float(r["max_abs_iv_diff_vs_two_leg"] or 0) in (0.0,) or math.isnan(float(r["max_abs_iv_diff_vs_two_leg"])) for r in k0)
    for w in (1, 10):
        want = con.execute("SELECT count(*) FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' AND status = 'ok' AND volume_threshold = ?", [w]).fetchone()[0]
        assert sum(int(r["n_eligible"]) for r in k0 if r["k0_policy"] == "k0_two_leg" and r["wing_threshold"] == str(w)) == want
    pols = {r["policy"] for r in read("VPE2_regime_retention")}
    assert len(pols) == out["policies"] == 21
    assert read("VPE2_extreme_cases") and read("VPE2_wing_threshold")


def test_cap_never_removes_k0():
    rows = [dict(side="put", moneyness=-0.3), dict(side="k0", moneyness=-0.2), dict(side="call", moneyness=0.05)]
    assert [r["side"] for r in v2.cap_strikes(rows, 0.10)] == ["k0", "call"]


def test_each_policy_uses_its_own_threshold(policy_run):  # noqa: F811
    con, s, *_ = policy_run
    info, _, records = v2.build(con, s, v2.load_config(s))
    stored = {(t, str(d), str(x), float(w)): (st, iv) for t, d, x, w, st, iv in con.execute(
        "SELECT ticker, trade_date, normalised_expiry, volume_threshold, status, iv FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg'").fetchall()}
    differ = 0
    for w in (1, 10, 100):
        for cid, r in records[f"w{w}|reference"].items():
            st, iv = stored[(*cid, float(w))]
            assert r["eligible"] == (st == "ok") and (not r["eligible"] or r["iv"] == iv)
            differ += stored[(*cid, float(w))] != stored[(*cid, 1.0)]
    assert differ          # otherwise this test could not tell thresholds apart
