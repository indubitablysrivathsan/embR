"""Row order of tied output rows, failure-reason precedence, and the comparison's diagnostics."""
import math

import duckdb
import pytest

from embr.db import execute_block, load_blocks
from embr.research import variance_pilot_compare as cmp_
from embr.research import variance_pilot_verify as ver
from embr.volatility.variance_strip import FAILURE_PRECEDENCE, estimate_strip

PAIR = ["missing_call_wing", "no_strike_at_or_below_forward"]


def tables(order):
    c = duckdb.connect()
    c.execute("CREATE SCHEMA res")
    for t in ("vp_chain_results", "vp_policy_results"):
        c.execute(f"CREATE TABLE res.{t}(ticker VARCHAR, maturity_role VARCHAR, trade_date INT, normalised_expiry INT, volume_threshold DOUBLE, rate_scenario VARCHAR, "
                  "k0_policy VARCHAR, status VARCHAR, failure_class VARCHAR, failure_reason VARCHAR)")
    for i, reason in enumerate(order):
        c.execute("INSERT INTO res.vp_chain_results VALUES ('N','next',?,1,100,'base','baseline','failed','insufficient_data',?)", [i, reason])
        c.execute("INSERT INTO res.vp_policy_results VALUES ('N','next',?,1,100,'base','k0_two_leg','failed','insufficient_data','x')", [i])
    c.execute("CREATE VIEW res.vp_policy_all AS SELECT * FROM res.vp_chain_results")
    return c


@pytest.mark.parametrize("name,column", [("VPX_policy_transitions", "baseline_reason"), ("VPX_policy_failures", "failure_reason")])
def test_tied_counts_have_one_order_whatever_the_storage_order(name, column):
    sql = next(b for b in load_blocks("07_variance_pilot/20_sensitivity.sql") if b.name == name).sql
    for order in (PAIR, PAIR[::-1]):
        cur = execute_block(tables(order), sql, {})
        i = [d[0] for d in cur.description].index(column)
        assert [r[i] for r in cur.fetchall()] == PAIR


@pytest.mark.parametrize("forward,puts,calls,expected", [
    (90.0, [1, 1, 1], [math.nan] * 3, "no_strike_at_or_below_forward"),     # also has no usable call wing
    (115.0, [math.nan] * 3, [math.nan] * 3, "no_premium_at_k0"),            # also both wings missing
    (115.0, [math.nan, 1, 1], [1, 1, math.nan], "missing_put_wing"),        # also missing call wing
])
def test_overlapping_failures_follow_the_declared_precedence(forward, puts, calls, expected):
    strikes = [100.0, 110.0, 120.0]
    assert estimate_strip(strikes, puts, calls, forward, 0.06, 0.1).failure_reason == expected
    raw = [(k, t, q, 100.0) for k, p, c in zip(strikes, puts, calls) for t, q in (("PE", p), ("CE", c))]
    assert ver.reconstruct(raw, forward, 36.5, 0.06, 1, "baseline", 365.0, 3, "CE", "PE")["reason"] == expected
    assert FAILURE_PRECEDENCE.index("no_strike_at_or_below_forward") < FAILURE_PRECEDENCE.index("missing_put_wing") < FAILURE_PRECEDENCE.index("missing_call_wing")


def test_verifier_applies_duplicate_precedence():
    raw = [(100.0, "PE", 1.0, 1.0), (100.0, "PE", 2.0, 1.0)]
    assert ver.reconstruct(raw, math.nan, 0, 0.06, 1, "baseline", 365.0, 3, "CE", "PE")["reason"] == FAILURE_PRECEDENCE[0]


def test_comparison_reports_reordered_rows_as_different_with_full_records(tmp_path):
    for run, order in (("run-one", PAIR), ("run-two", PAIR[::-1])):
        d = tmp_path / f"variance_pilot_{run}"
        d.mkdir()
        (d / "x.csv").write_text("key,reason\n" + "".join(f"1,{r}\n" for r in order))
    r = cmp_.compare_runs(tmp_path / "variance_pilot_run-one", tmp_path / "variance_pilot_run-two")[0]
    assert r["status"] == "different" and "same rows, different order" in r["first_mismatch"]
    assert r["record_a"] == f"key=1; reason={PAIR[0]}" and r["record_b"] == f"key=1; reason={PAIR[1]}"
