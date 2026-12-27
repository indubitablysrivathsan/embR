"""Hand-computable and exhaustive checks of the block bootstrap, HAC and past-only regimes, against an independent reference."""
import importlib.util
import itertools
import math
from pathlib import Path

import numpy as np
import pytest

from embr.research import variance_spread_review as vr
from embr.stats import dependence as dep

spec = importlib.util.spec_from_file_location("ref", Path(__file__).resolve().parents[1] / "scripts" / "check_bootstrap_reference.py")
ref = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ref)


def row(date, expiry, value):
    return dict(trade_date=date, normalised_expiry=expiry, variance_spread=value)


# irregular dates, two empty months (Jan, Mar 2024), unequal counts (3, 0, 0, 1, 2), a duplicated date
ROWS = [row("2023-11-03", "A", 1.0), row("2023-11-03", "A", 2.0), row("2023-11-29", "A", 3.0),
        row("2024-02-07", "B", 10.0), row("2024-03-11", "C", -4.0), row("2024-03-12", "C", -2.0)]


def run(rows, length, reps=2000, min_blocks=0, units=vr.calendar_units, **kw):
    idx, n = units(rows, **kw)
    return dep.block_bootstrap([r["variance_spread"] for r in rows], idx, n, dep.expiry_weights([r["normalised_expiry"] for r in rows]), length=length,
                               replications=reps, confidence=0.95, seed=42, label="s|ALL|calendar_units", min_effective_blocks=min_blocks)


def test_month_membership_keeps_empty_months_across_year_end():
    idx, n = vr.calendar_units(ROWS)
    assert n == 5 and idx == [0, 0, 0, 3, 4, 4]          # Nov, Dec(empty), Jan(empty), Feb, Mar
    assert vr.calendar_units(ROWS[::-1]) == (idx[::-1], 5)


class AllStarts:
    """Stands in for block_indices: every possible tuple of block starts exactly once (the exact bootstrap distribution)."""

    def __call__(self, n_units, length, replications, rng):
        k = math.ceil(n_units / length)
        starts = list(itertools.product(range(n_units - length + 1), repeat=k))
        return np.array([[u for s in t for u in range(s, s + length)][:n_units] for t in starts])


def test_exhaustive_tiny_sample_matches_hand_computation(monkeypatch):
    rows = [row("2024-01-01", "A", 0.0), row("2024-01-02", "A", 0.0), row("2024-02-01", "B", 3.0), row("2024-03-01", "C", 9.0)]
    monkeypatch.setattr(dep, "block_indices", AllStarts())
    out = run(rows, 2)
    # units [0,0], [3], [9]; L=2, n=3: starts in {0,1}^2, keep 3 units:
    means = [(0 + 0 + 3 + 0 + 0) / 5, (0 + 0 + 3 + 3) / 4, (3 + 9 + 0 + 0) / 4, (3 + 9 + 3) / 3]
    equal = [3 / 3.0, 6 / 3.0, 12 / 3.0, 15 / 3.0]        # a whole repeated expiry counts once per draw
    for stat, expect in (("mean", means), ("equal_expiry_mean", equal)):
        lo, hi = np.quantile(expect, [0.025, 0.975])
        assert (out["stats"][stat]["lower"], out["stats"][stat]["upper"]) == pytest.approx((lo, hi)), stat
    assert out["stats"]["mean"]["estimate"] == 3.0 and out["stats"]["equal_expiry_mean"]["estimate"] == 4.0


def test_sampled_blocks_are_contiguous_uniform_starts_with_replacement():
    idx = dep.block_indices(7, 3, 40000, np.random.default_rng(0))
    assert idx.shape == (40000, 7)
    for a, b in ((0, 3), (3, 6)):
        assert (np.diff(idx[:, a:b], axis=1) == 1).all()
    share = np.bincount(idx[:, 0], minlength=7) / 40000
    assert share[:5] == pytest.approx([0.2] * 5, abs=0.01) and share[5:].sum() == 0       # n-L+1 = 5 starts, no wrapping
    assert (idx[:, 0] == idx[:, 3]).mean() == pytest.approx(0.2, abs=0.01)                # with replacement
    assert set(idx.ravel().tolist()) == set(range(7))


@pytest.mark.parametrize("length", [1, 2, 3, 5])
def test_matches_reference_on_irregular_sample(length):
    out = run(ROWS, length)
    other = ref.bootstrap(ref.build_units(ROWS, "calendar_units"), "s|ALL|calendar_units", length, 2000, 0.95, 42)
    for stat, (lo, hi) in other.items():
        assert (out["stats"][stat]["lower"], out["stats"][stat]["upper"]) == pytest.approx((lo, hi), abs=1e-12), stat


def test_insufficient_single_and_oversized_blocks():
    assert run(ROWS, 3, min_blocks=10)["status"] == "insufficient_blocks"
    one = run([row("2024-01-01", "A", 1.0), row("2024-01-09", "A", 2.0)], 1, min_blocks=10)
    assert one["status"] == "insufficient_blocks" and one["effective_blocks"] == 1 and one["stats"]["mean"]["lower"] is None
    assert run(ROWS, 6)["status"] == "insufficient_blocks"                                 # longer than the 5 months available
    assert run(ROWS, 1)["effective_blocks"] == 3                                           # empty months do not count


def test_expiry_units_keep_cycles_without_eligible_rows():
    rows = [row("2024-01-02", "2024-01-25", 1.0), row("2024-03-02", "2024-03-28", 2.0)]
    calendar = ["2023-12-28", "2024-01-25", "2024-02-29", "2024-03-28", "2024-04-25"]
    assert vr.expiry_units(rows, calendar) == ([0, 2], 3)
    assert vr.expiry_units(rows) == ([0, 1], 2)                                            # no calendar: the rows' own expiries


def test_hac_matches_reference_and_row_lags_cover_every_overlap():
    x = [1.0, 4.0, 2.0, 8.0, 5.0, 7.0]
    for lag in (0, 1, 3, 5):
        assert dep.newey_west(x, lag) == pytest.approx(ref.hac_se(x, lag), abs=1e-14)
    sessions = [0, 1, 2, 7, 8, 30]                                                          # irregular rows: k rows always span >= k sessions
    assert all(b - a >= j - i for (i, a), (j, b) in itertools.combinations(enumerate(sessions), 2))


def test_regime_thresholds_exclude_current_and_future_values():
    series = [(i, float(v)) for i, v in enumerate([1, 2, 3, 4, 100, 3.5])]
    out = dep.expanding_regimes(series, 0.5, 0.9, 4)
    assert [out[i] for i in range(4)] == ["unknown"] * 4                                   # needs 4 PAST values
    assert out[4] == "stress"
    # past of t=5 is [1,2,3,4,100]: median 3 -> elevated. Including 3.5 itself would give median 3.25, still elevated:
    assert out[5] == "elevated"
    # current value must not move its own threshold: past [0,0,0,10], value 10 is not ABOVE the past maximum
    assert dep.expanding_regimes([(0, 0.0), (1, 0.0), (2, 0.0), (3, 10.0), (4, 8.0)], 0.5, 0.75, 4)[4] == "stress"
