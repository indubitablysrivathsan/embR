import csv
import importlib.util
import math
from pathlib import Path

import numpy as np
import pytest

from embr.research import realised_variance as rvjob
from embr.research import variance_spread as vs
from embr.research import variance_spread_review as vr
from embr.research.variance_pilot_review import PilotReviewError
from embr.stats import dependence as dep

from .test_variance_policies import policy_run  # noqa: F401


def boot(values, units, n_units, length=2, reps=400, min_blocks=2, label="x", weights=None):
    w = np.ones(len(values)) if weights is None else weights
    return dep.block_bootstrap(values, units, n_units, w, length=length, replications=reps, confidence=0.95, seed=42, label=label, min_effective_blocks=min_blocks)


def test_blocks_are_consecutive_and_stay_in_range():
    idx = dep.block_indices(10, 3, 200, np.random.default_rng(1))
    assert idx.shape == (200, 10) and idx.min() >= 0 and idx.max() <= 9
    full = idx[:, :9].reshape(200, 3, 3)
    assert (np.diff(full, axis=2) == 1).all()


def test_whole_units_are_resampled_not_rows():
    # two units of 50 identical values: a replicate mean can only be a multiple of 1/10 (10 unit draws), never a row-level mixture
    values = np.repeat(np.arange(10) % 2, 50).astype(float)
    out = boot(values, np.repeat(np.arange(10), 50), 10, length=1, min_blocks=5)
    assert out["stats"]["mean"]["se"] == pytest.approx(math.sqrt(0.25 / 10), rel=0.15)          # iid rows would give about 0.022
    again = boot(values, np.repeat(np.arange(10), 50), 10, length=1, min_blocks=5)
    assert again == out and boot(values, np.repeat(np.arange(10), 50), 10, length=1, min_blocks=5, label="y") != out


def test_insufficient_blocks_and_equal_expiry_estimate():
    values, units = [1.0, 1.0, 1.0, 5.0], [0, 0, 0, 1]
    w = dep.expiry_weights(["a", "a", "a", "b"])
    out = boot(values, units, 2, length=1, min_blocks=10, weights=w)
    assert out["status"] == "insufficient_blocks" and out["stats"]["mean"]["lower"] is None
    assert out["stats"]["mean"]["estimate"] == 2.0 and out["stats"]["equal_expiry_mean"]["estimate"] == pytest.approx(3.0)
    assert boot([], [], 0)["status"] == "empty_sample"


def test_newey_west_against_hand_formula():
    x = np.array([1.0, 2.0, 4.0, 3.0, 5.0])
    u = x - x.mean()
    g = [float(u[k:] @ u[:len(u) - k]) / 5 for k in range(3)]
    assert dep.newey_west(x, 2) == pytest.approx(math.sqrt((g[0] + 2 * (2 / 3 * g[1] + 1 / 3 * g[2])) / 5))
    assert dep.newey_west(np.ones(50), 5) == 0 and math.isnan(dep.newey_west([1.0], 0))
    rng = np.random.default_rng(3)
    e = rng.standard_normal(4000)
    ar = np.empty_like(e)
    ar[0] = e[0]
    for i in range(1, len(e)):
        ar[i] = 0.8 * ar[i - 1] + e[i]
    assert dep.newey_west(e, 30) == pytest.approx(dep.newey_west(e, 0), rel=0.2)
    assert dep.newey_west(ar, 30) > 2 * dep.newey_west(ar, 0)


def test_non_overlapping_selection():
    starts = ["01", "02", "05", "06", "09", "12"]
    ends = ["05", "05", "09", "09", "12", "15"]
    assert dep.non_overlapping(starts, ends) == [0, 2, 4, 5]
    assert dep.non_overlapping(starts, ends, offset=1) == [1, 2, 4, 5]
    for sel in (dep.non_overlapping(starts, ends), dep.non_overlapping(starts, ends, 1)):
        assert all(starts[b] >= ends[a] for a, b in zip(sel, sel[1:]))


def test_pairing_describe_months_and_labels():
    row = lambda role, d, s, status="OK": dict(maturity_role=role, ticker="N", trade_date=d, normalised_expiry="x", variance_spread=s, status=status)
    rows = [row("current", "d1", 3.0), row("next", "d1", 1.0), row("current", "d2", 2.0), row("next", "d3", 2.0), row("next", "d2", 9.0, "INELIGIBLE_IMPLIED_VARIANCE")]
    diff, a, b = vr.paired(rows, [("maturity_role", "current")], [("maturity_role", "next")], ["trade_date"])
    assert [d["difference"] for d in diff] == [2.0] and (a, b) == (1, 1)
    assert vr.months_between("2023-11-30", "2024-02-01") == ["2023-11", "2023-12", "2024-01", "2024-02"]
    assert vr.describe([], 5)[0] == 0
    assert vs.sample_label("OK", "BANKNIFTY", "next", 0.1, "OK") == ("experimental", "eligible_ok")
    assert vs.sample_label("INELIGIBLE_IMPLIED_VARIANCE", "NIFTY", "next", None, "OK") == ("excluded", "estimator_failed")
    assert vs.sample_label("INELIGIBLE_IMPLIED_VARIANCE", "NIFTY", "next", 0.1, "OK")[0] == "selection_diagnostic"


@pytest.fixture(scope="module")
def built(policy_run):  # noqa: F811
    con, s, *_ = policy_run
    con.execute("BEGIN")
    mp = pytest.MonkeyPatch()
    rv_cfg, cfg = rvjob.load_config, vs.load_config
    mp.setattr(rvjob, "load_config", lambda st: {**rv_cfg(st), "expected_eligible": None})
    small = lambda st: {**cfg(st), "expected_successful": None, "min_group_size": 3, "bootstrap": {**cfg(st)["bootstrap"], "replications": 100, "min_effective_blocks": 2}}
    mp.setattr(vs, "load_config", small)
    mp.setattr(vr, "load_config", small)
    con.execute("UPDATE canon.idx_eod SET close = close * (1 + 0.01 * (dayofyear(trade_date) % 3))")
    rvjob.build(con, s, "pol-run")
    before = (rvjob.output_dir(s, "pol-run") / "RV_observations.csv").read_bytes()
    vs.build(con, s, "pol-run")
    vr.review(s, "pol-run")
    yield con, s, vs.spread_dir(s, "pol-run"), before
    mp.undo()
    con.execute("ROLLBACK")


def read(folder, name):
    with open(folder / f"{name}.csv", newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_all_rows_preserved_and_outputs_deterministic(built):
    con, s, folder, before = built
    sample = read(folder, "VSR02_observation_sample")
    rv = read(rvjob.output_dir(s, "pol-run"), "RV_observations")
    assert len(sample) == len(rv) and (rvjob.output_dir(s, "pol-run") / "RV_observations.csv").read_bytes() == before
    assert all(r["passed"] == "True" for r in read(folder, "VSR20_reconciliation"))
    first = read(folder, "VSR_fingerprint")
    vs.build(con, s, "pol-run")
    vr.review(s, "pol-run")
    assert read(folder, "VSR_fingerprint") == first and len(first) == 21
    assert read(folder, "VSR13_paired_maturity_comparison") and read(folder, "VSR15_eligibility_selection")


def test_sql_checks_pass_and_detect_tampering(built):
    con, s, folder, _ = built
    spec = importlib.util.spec_from_file_location("runner", Path(__file__).resolve().parents[1] / "scripts" / "run_variance_spread_sql.py")
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    results = runner.run_checks(con, s, "pol-run")
    assert len(results) == 9 and all(n > 0 and bad == 0 for _, n, bad in results), results
    path = folder / "VSR02_observation_sample.csv"
    original = path.read_bytes()
    rows = read(folder, "VSR02_observation_sample")
    i = next(i for i, r in enumerate(rows) if r["status"] == "OK")
    rows[i]["variance_spread"] = str(float(rows[i]["variance_spread"]) + 1)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    bad = {name for name, _, n in runner.run_checks(con, s, "pol-run") if n}
    path.write_bytes(original)
    assert "variance_and_volatility_spread_arithmetic" in bad and "descriptive_summary_ALL" in bad


def test_rv_output_must_match_its_fingerprint(built):
    con, s, *_ = built
    path = rvjob.output_dir(s, "pol-run") / "RV_observations.csv"
    original = path.read_bytes()
    path.write_bytes(original + b"\n")
    try:
        with pytest.raises(PilotReviewError, match="fingerprint"):
            vs.build(con, s, "pol-run")
    finally:
        path.write_bytes(original)


def test_expiry_blocks_use_upstream_calendar_including_unobserved_cycles(built):
    con, s, folder, _ = built
    calendar = read(folder, "VSR00_expiry_calendar")
    assert [(c["ticker"], c["expiry"]) for c in calendar] == vs.expiry_calendar(con)
    rows = vr.read_sample(folder / "VSR02_observation_sample.csv")
    known = {t: {c["expiry"] for c in calendar if c["ticker"] == t} for t in ("NIFTY", "BANKNIFTY")}
    series = lambda r: f"{r['ticker']}/{r['maturity_role']}"
    ok = sorted({r["normalised_expiry"] for r in rows if r["status"] == "OK" and series(r) == "NIFTY/current"})
    assert len(ok) > 1
    phantom = ok[0][:-2] + f"{int(ok[0][-2:]) + 1:02d}"          # an upstream cycle with no observation of any kind
    assert ok[0] < phantom < ok[-1] and phantom not in known["NIFTY"]

    def n_units(cal):
        head, data = vr.tables_from(rows, vr.load_config(s), cal)["VSR10_expiry_block_bootstrap"]
        return next(int(r[head.index("n_units")]) for r in data if r[0] == "NIFTY/current")

    assert n_units({**known, "NIFTY": known["NIFTY"] | {phantom}}) == n_units(known) + 1
