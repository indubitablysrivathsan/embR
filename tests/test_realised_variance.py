import csv
import datetime as dt
import math

import pytest

from embr.db import load_blocks
from embr.research import realised_variance as job
from embr.research import realised_variance_review as rev
from embr.research.variance_pilot_review import PilotReviewError
from embr.volatility import realised_variance as rv

from .test_variance_policies import policy_run  # noqa: F401

D = [dt.date(2024, 1, d) for d in (4, 5, 8, 9, 10)]          # Thu, Fri, Mon, Tue, Wed
PRICES = [100.0, 102.0, 99.0, 101.0, 104.0]


def series(prices=PRICES, dates=D):
    return rv.prepare_series([(d, p, None) for d, p in zip(dates, prices)])


def h(start=D[1], end=D[3], s=None, **kw):
    return rv.horizon(start, end, D, series() if s is None else s, **kw)


def test_constant_prices_give_zero():
    out = h(D[0], D[4], series([100.0] * 5))
    assert out["status"] == "OK" and out["rv_sum"] == 0 and out["rv_volatility"] == 0 and out["n_observed"] == 4


def test_known_path_excludes_observation_day_includes_expiry_and_uses_calendar_days():
    out = h()                                       # observe Fri 5th, expiry Tue 9th
    want = math.log(99 / 102) ** 2 + math.log(101 / 99) ** 2          # NOT ln(102/100), NOT ln(104/101)
    assert out["rv_sum"] == pytest.approx(want, rel=1e-14)
    assert out["n_expected"] == out["n_observed"] == 2 and out["maturity_years"] == 4 / 365
    assert out["rv_annualised"] == pytest.approx(want * 365 / 4, rel=1e-14) and out["rv_volatility"] ** 2 == pytest.approx(out["rv_annualised"])
    assert (out["start_close"], out["expiry_close"]) == (102.0, 101.0)


@pytest.mark.parametrize("kwargs,status", [
    (dict(end=D[1]), "NONPOSITIVE_MATURITY"),
    (dict(start=D[3], end=D[1]), "NONPOSITIVE_MATURITY"),
    (dict(end=dt.date(2024, 1, 25)), "INCOMPLETE_EXPIRY_HORIZON"),
    (dict(s=series([102, 101], [D[1], D[3]])), "MISSING_INDEX_SESSION"),
    (dict(s=series([100, 99, 101, 104], [D[0], D[2], D[3], D[4]])), "MISSING_START_PRICE"),
    (dict(s=series([100, 102, 0.0, 101, 104])), "NONPOSITIVE_INDEX_PRICE"),
    (dict(s=series([100, 102, 99, 99, 101], [D[0], D[1], D[2], D[2], D[3]])), "DUPLICATE_INDEX_PRICE"),
])
def test_failures_are_explicit_and_never_partial(kwargs, status):
    out = h(**kwargs)
    assert out["status"] == status and out["rv_sum"] is None and out["rv_annualised"] is None


def test_no_session_in_horizon_and_scheduled_session_beyond_data():
    sat = dt.date(2024, 1, 6)
    assert rv.horizon(D[1], sat, D, series())["status"] == "MISSING_INDEX_SESSION"          # expiry that is not a session
    short = series(PRICES[:3], D[:3])
    out = rv.horizon(D[1], D[3], D, short)
    assert out["status"] == "INCOMPLETE_EXPIRY_HORIZON" and (out["n_expected"], out["n_observed"]) == (2, 1)


def test_prev_close_break_is_a_warning_only():
    s = rv.prepare_series([(d, p, 90.0) for d, p in zip(D, PRICES)])
    out = rv.horizon(D[1], D[3], D, s, warn_prev_close_tol=1e-4)
    assert out["status"] == "OK" and "index_prev_close_mismatch" in out["warnings"]


@pytest.fixture(scope="module")
def built(policy_run):  # noqa: F811
    con, s, *_ = policy_run
    con.execute("BEGIN")
    real = job.load_config
    mp = pytest.MonkeyPatch()
    mp.setattr(job, "load_config", lambda st: {**real(st), "expected_eligible": None})
    con.execute("ALTER TABLE canon.idx_eod ADD COLUMN IF NOT EXISTS index_name VARCHAR")
    con.execute("ALTER TABLE canon.idx_eod ADD COLUMN IF NOT EXISTS prev_close DOUBLE")
    con.execute("UPDATE canon.idx_eod SET close = close * (1 + 0.01 * (dayofyear(trade_date) % 3))")          # make returns non-trivial
    out = job.build(con, s, "pol-run")
    yield con, s, out, job.output_dir(s, "pol-run")
    mp.undo()
    con.execute("ROLLBACK")


def read(folder, name):
    with open(folder / f"{name}.csv", newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_universe_and_primary_comparison(built):
    con, s, _, folder = built
    rows = read(folder, "RV_observations")
    n = con.execute("SELECT count(*) FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' AND volume_threshold = 10").fetchone()[0]
    assert len(rows) == n
    assert any(r["status"] == "OK" for r in rows) and any(r["status"] == "INELIGIBLE_IMPLIED_VARIANCE" for r in rows)
    for r in rows:
        assert (r["variance_spread"] != "") == (r["status"] == "OK")
        assert r["status"] != "OK" or r["implied_eligible"] == "True"
    keys = [(r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"]) for r in rows]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)


def test_review_reconciles_and_is_deterministic(built):
    _, s, out, folder = built
    rev.review(s, "pol-run")
    first = read(folder, "RV_fingerprint")
    assert job.build(built[0], s, "pol-run")["md5"] == out["md5"]
    rev.review(s, "pol-run")
    assert read(folder, "RV_fingerprint") == first
    assert all(r["n_violations"] == "0" and int(r["n_checked"]) > 0 for r in read(folder, "RV_reconciliation"))
    comp = read(folder, "RV_implied_vs_realised")
    ok = [r for r in read(folder, "RV_observations") if r["status"] == "OK"]
    assert sum(int(r["n"]) for r in comp) == len(ok)


def test_reconciliation_sql_recomputes_the_same_numbers(built):
    con, _, _, folder = built
    res = {}
    for block in load_blocks("08_realised_variance/10_reconcile.sql"):
        cur = con.execute(block.sql.replace("RV_CSV", (folder / "RV_observations.csv").as_posix()))
        res[block.name] = [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()]
    q12, q11 = res["Q12_independent_realised_variance"][0], res["Q11_join_keys"][0]
    assert q12["n_checked"] > 0 and q12["n_return_count_mismatch"] == q12["n_sum_mismatch"] == q12["n_annualisation_mismatch"] == 0
    assert q11["n_pilot"] == q11["n_output"] and q11["n_pilot_without_output"] == q11["n_output_without_pilot"] == q11["n_implied_variance_mismatch"] == 0


def test_index_prices_never_change_implied_values(built):
    con, s, _, folder = built
    pick = lambda: [(r["implied_variance"], r["implied_eligible"]) for r in read(folder, "RV_observations")]
    before, sums = pick(), [r["realised_variance_sum"] for r in read(folder, "RV_observations")]
    con.execute("UPDATE canon.idx_eod SET close = close * (1 + 0.02 * (dayofyear(trade_date) % 2))")
    job.build(con, s, "pol-run")
    assert pick() == before and [r["realised_variance_sum"] for r in read(folder, "RV_observations")] != sums


def test_frozen_counts_are_enforced(built, monkeypatch):
    con, s, *_ = built
    real = job.load_config
    monkeypatch.setattr(job, "load_config", lambda st: {**real(st), "expected_eligible": {"NIFTY/current": 1}})
    with pytest.raises(PilotReviewError, match="frozen counts"):
        job.build(con, s, "pol-run")
