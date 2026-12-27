import csv
import importlib.util
import json
from pathlib import Path

import pytest

from embr.research import realised_variance as rvjob
from embr.research import variance_spread as vs
from embr.research import variance_spread_final as fin
from embr.research import variance_spread_review as vr
from embr.research.variance_pilot_review import PilotReviewError
from embr.stats import dependence as dep

from .test_variance_policies import policy_run  # noqa: F401


def test_overlap_boundary_and_selection_rules():
    assert not dep.horizons_overlap([("01", "05"), ("05", "09")]) and dep.horizons_overlap([("05", "09"), ("01", "06")])
    c = [("d1", 16), ("d2", 12), ("d3", 30)]
    assert dep.closest_to_target(c, 14, 3) == 0          # tie 16 vs 12 -> larger DTE
    assert dep.closest_to_target(c, 21, 3) is None
    assert [dep.expiry_position(["d3", "d1", "d4", "d2"], p) for p in ("earliest", "mid", "latest")] == [1, 3, 2]


def test_one_per_expiry_is_thinned_when_horizons_overlap_and_offsets_converge():
    row = lambda d, e, dte: dict(ticker="N", maturity_role="next", trade_date=d, normalised_expiry=e, dte_calendar_days=dte, variance_spread=1.0, implied_variance=2.0, realised_variance_annualised=1.0)
    rows = [row("2024-01-01", "2024-02-15", 45), row("2024-01-20", "2024-03-02", 42), row("2024-03-10", "2024-04-21", 42)]
    sel, excl = fin.nonoverlap(rows, dict(dte_targets={"next": [42]}, dte_tolerance_days=3, positions=["earliest"]), [0])
    assert [r["trade_date"] for r in sel[("N", "next", "fixed_dte", "42")]] == ["2024-01-01", "2024-03-10"]
    assert [e[-1] for e in excl if e[2] == "fixed_dte"] == ["overlaps_previous_selection"]
    days = [row(f"2024-{m:02d}-{d:02d}", f"2024-{m:02d}-28", 28 - d) for m in range(1, 7) for d in range(1, 21)]
    sel, _ = fin.nonoverlap(days, dict(dte_targets={"next": []}, dte_tolerance_days=3, positions=[]), [0, 5])
    a, b = ({r["trade_date"] for r in sel[("N", "next", f"greedy_offset_{o}", "")]} for o in (0, 5))
    matrix = fin.nonoverlap_tables(sel, [])["nonoverlap_overlap_matrix"][1]
    assert len(a & b) == len(a) - 1 and matrix[0][7] == pytest.approx(len(a & b) / len(a | b))          # identical after the first pick


def test_ex_ante_labels_ignore_the_future_and_labels_are_single_valued():
    base = [(i, float(i % 10)) for i in range(60)]
    early = dep.expanding_regimes(base, 0.7, 0.9, 20)
    later = dep.expanding_regimes(base + [(i, 1000.0) for i in range(60, 90)], 0.7, 0.9, 20)
    assert all(later[i] == early[i] for i in range(60)) and early[0] == "unknown" and "stress" in early.values()
    rows = [dict(ticker="N", maturity_role="current", trade_date=d, normalised_expiry="2021-01-01", realised_variance_annualised=v, regime="normal")
            for d, v in (("2020-02-14", 1.0), ("2020-02-15", 2.0), ("2020-06-30", 3.0), ("2020-07-01", 4.0))]
    long = fin.classify_regimes(rows, {}, dict(covid_period=["2020-02-15", "2020-06-30"]))
    assert [r["label"] for r in long if r["classification_type"] == "historical_period"] == ["pre_covid", "covid_disruption", "covid_disruption", "post_covid"]
    assert [r["label"] for r in long if r["classification_type"] == "ex_post_subsequent_rv_tercile"] == ["low_rv", "low_rv", "mid_rv", "high_rv"]
    assert len({(r["trade_date"], r["classification_type"]) for r in long}) == len(long)


def test_waterfall_stages_and_display_never_invents_zero():
    c = dict(estimator_status="ok", failure_reason=None, k0=100.0, call_close=1.0, call_volume=0, put_close=1.0, put_volume=5)
    assert fin.first_failure(c, "OK") == "k0_call_positive_and_traded"
    assert fin.first_failure(dict(c, call_volume=2), "OK") is None
    assert fin.first_failure(dict(c, call_volume=2), "INCOMPLETE_EXPIRY_HORIZON") == "complete_realised_horizon"
    assert fin.first_failure(dict(c, call_volume=2, estimator_status="failed", failure_reason="missing_put_wing"), "OK") == "otm_wing_liquidity"
    with pytest.raises(PilotReviewError, match="no waterfall stage"):
        fin.first_failure(dict(c, estimator_status="failed", failure_reason="something_new"), "OK")
    assert fin.display(None) == "" and fin.display("") == "" and fin.display(float("nan")) == "" and fin.display("0.00642911") == "0.006429"


@pytest.fixture(scope="module")
def final(policy_run):  # noqa: F811
    con, s, *_ = policy_run
    con.execute("BEGIN")
    mp = pytest.MonkeyPatch()
    rv_cfg, cfg = rvjob.load_config, vs.load_config
    mp.setattr(rvjob, "load_config", lambda st: {**rv_cfg(st), "expected_eligible": None})
    small = lambda st: {**cfg(st), "expected_successful": None, "min_group_size": 3, "bootstrap": {**cfg(st)["bootstrap"], "replications": 100, "min_effective_blocks": 2}}
    for mod in (vs, vr):
        mp.setattr(mod, "load_config", small)
    mp.setattr(fin, "load_review_config", small)
    con.execute("UPDATE canon.idx_eod SET close = close * (1 + 0.01 * (dayofyear(trade_date) % 3))")
    rvjob.build(con, s, "pol-run")
    vs.build(con, s, "pol-run")
    vr.review(s, "pol-run")
    spec = importlib.util.spec_from_file_location("runner2", Path(__file__).resolve().parents[1] / "scripts" / "run_variance_spread_sql.py")
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    runner.run_checks(con, s, "pol-run")
    out = fin.finalise(con, s, "pol-run")
    yield con, s, out, vs.spread_dir(s, "pol-run") / "publication"
    mp.undo()
    con.execute("ROLLBACK")


def test_outputs_reconcile_render_and_repeat(final):
    con, s, out, folder = final
    read = lambda n: list(csv.DictReader(open(folder / f"{n}.csv", newline="", encoding="utf-8")))
    assert out["figures"] == 12 and all((folder / f).stat().st_size > 2000 for f in ("figure1_mean_spread_ci.png", "figure6_implied_vs_realised.pdf"))
    assert all(r["passed"] == "True" for r in read("final_reconciliation"))
    assert all(r["bootstrap_p_value_if_available"] == "" for r in read("table3_primary_inference"))
    assert read("table1_sample_construction") and read("nonoverlap_exclusions") is not None and read("regime_summary")
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["primary_block_length"] == 3 and manifest["code_version_or_commit"]
    first = read("publication_fingerprint")
    fin.finalise(con, s, "pol-run")
    assert read("publication_fingerprint") == first


def test_refuses_unclean_or_changed_inputs(final):
    con, s, _, folder = final
    path = folder.parent / "VSR09_calendar_block_bootstrap.csv"
    original = path.read_bytes()
    fin.finalise(con, s, "pol-run", figures=False)
    assert (folder / "manifest.json").is_file()
    path.write_bytes(original + b"x\n")
    try:
        with pytest.raises(PilotReviewError, match="VSR_fingerprint"):
            fin.finalise(con, s, "pol-run", figures=False)
        assert not (folder / "manifest.json").exists() and not (folder / "publication_fingerprint.csv").exists()
    finally:
        path.write_bytes(original)


def test_stored_intervals_match_independent_reference(final):
    con, s, _, folder = final
    spec = importlib.util.spec_from_file_location("ref", Path(__file__).resolve().parents[1] / "scripts" / "check_bootstrap_reference.py")
    ref = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ref)
    results = ref.compare(folder.parent, vs.load_config(s))          # vs.load_config is patched to the small test settings by the fixture
    assert results and {r[0][:5] for r in results} >= {"VSR09", "VSR10"} and all(r[-1] for r in results), [r for r in results if not r[-1]][:3]
