"""Dependence-aware inference for overlapping observations. Pure numpy.

Moving block bootstrap (not circular): units are CONSECUTIVE calendar months (or expiry cycles); the caller includes empty units so blocks keep adjacency.
The mean is pooled over drawn observations (observation-weighted). Percentile intervals.
A drawn block brings every observation inside it. Each observation carries an equal-expiry weight 1 / (observations of its expiry),
so the equal-expiry mean at the point estimate is the mean of expiry means, and repeated draws accumulate.
"""
from __future__ import annotations

import math
import zlib

import numpy as np

STATS = ("mean", "median", "positive_pct", "equal_expiry_mean")


def expiry_weights(expiries) -> np.ndarray:
    _, inverse, counts = np.unique(np.asarray(expiries), return_inverse=True, return_counts=True)
    return 1.0 / counts[inverse]


def point(values: np.ndarray, weights: np.ndarray) -> dict:
    return dict(mean=float(values.mean()), median=float(np.median(values)), positive_pct=float(100 * (values > 0).mean()),
                equal_expiry_mean=float((values * weights).sum() / weights.sum()))


def block_indices(n_units: int, length: int, replications: int, rng) -> np.ndarray:
    """(replications, n_units) unit indices: ceil(n/L) blocks of L consecutive units with uniform start, truncated to n."""
    if not 1 <= length <= n_units:
        raise ValueError("block length must be between 1 and the number of units")
    k = math.ceil(n_units / length)
    starts = rng.integers(0, n_units - length + 1, size=(replications, k))
    return (starts[:, :, None] + np.arange(length)).reshape(replications, -1)[:, :n_units]


def block_bootstrap(values, unit_index, n_units: int, weights, *, length: int, replications: int, confidence: float, seed: int, label: str,
                    min_effective_blocks: float) -> dict:
    values, unit_index, weights = np.asarray(values, float), np.asarray(unit_index, int), np.asarray(weights, float)
    n_data = len(np.unique(unit_index)) if values.size else 0
    out = dict(status="ok", n=int(values.size), n_units=int(n_units), n_units_with_data=n_data, effective_blocks=n_data / length, block_length=length,
               seed=seed, successful_replications=0, stats={})
    if not values.size:
        out["status"] = "empty_sample"
        return out
    est = point(values, weights)
    out["stats"] = {s: dict(estimate=est[s], se=None, lower=None, upper=None) for s in STATS}
    if length > n_units or n_data / length < min_effective_blocks:
        out["status"] = "insufficient_blocks"
        return out
    rng = np.random.default_rng([seed, zlib.crc32(label.encode()), length])
    order = np.argsort(unit_index, kind="stable")
    bounds = np.searchsorted(unit_index[order], np.arange(n_units + 1))
    members = [order[bounds[u]:bounds[u + 1]] for u in range(n_units)]
    count = np.array([m.size for m in members], float)
    total = np.array([values[m].sum() for m in members])
    positive = np.array([(values[m] > 0).sum() for m in members], float)
    wsum = np.array([weights[m].sum() for m in members])
    wtotal = np.array([(weights[m] * values[m]).sum() for m in members])
    draws = block_indices(n_units, length, replications, rng)
    n = count[draws].sum(axis=1)
    keep = n > 0
    draws, n = draws[keep], n[keep]
    reps = dict(mean=total[draws].sum(axis=1) / n, positive_pct=100 * positive[draws].sum(axis=1) / n,
                equal_expiry_mean=wtotal[draws].sum(axis=1) / wsum[draws].sum(axis=1),
                median=np.array([np.median(values[np.concatenate([members[u] for u in row])]) for row in draws]))
    alpha = (1.0 - confidence) / 2.0
    out["successful_replications"] = int(keep.sum())
    for s in STATS:
        lo, hi = np.quantile(reps[s], [alpha, 1 - alpha])
        out["stats"][s].update(se=float(np.std(reps[s], ddof=1)), lower=float(lo), upper=float(hi))
    return out


def newey_west(values, lag: int) -> float:
    """Standard error of the mean with a Bartlett kernel: lrv = g0 + 2 * sum_{k<=L} (1 - k/(L+1)) g_k, se = sqrt(lrv / n)."""
    x = np.asarray(values, float)
    n = x.size
    if n < 2 or not 0 <= lag < n:
        return math.nan
    u = x - x.mean()
    lrv = float(u @ u) / n
    for k in range(1, lag + 1):
        lrv += 2.0 * (1.0 - k / (lag + 1.0)) * float(u[k:] @ u[:-k]) / n
    return math.sqrt(max(lrv, 0.0) / n)


def automatic_lag(n: int) -> int:
    return int(math.floor(4 * (n / 100.0) ** (2.0 / 9.0)))


def non_overlapping(starts, ends, offset: int = 0) -> list[int]:
    """Positions of a greedy selection: rows sorted by start; take the offset-th, then each next row whose start >= the last selected end.
    Returns cover (start, end], so start == previous end shares no return. Uses dates only, never outcomes."""
    order = sorted(range(len(starts)), key=lambda i: (starts[i], ends[i]))
    chosen, last = [], None
    for i in order[offset:]:
        if last is None or starts[i] >= last:
            chosen.append(i)
            last = ends[i]
    return chosen


def horizons_overlap(intervals) -> bool:
    """True if any two (start, end] return intervals share a date. end == next start is allowed."""
    ordered = sorted(intervals)
    return any(b[0] < a[1] for a, b in zip(ordered, ordered[1:]))


def closest_to_target(candidates, target: int, tolerance: int):
    """candidates: (trade_date, dte). Nearest DTE within tolerance; ties -> the LARGER DTE (earlier date), then the earlier date. None if none."""
    near = [(abs(d - target), -d, t, i) for i, (t, d) in enumerate(candidates) if abs(d - target) <= tolerance]
    return min(near)[3] if near else None


def expiry_position(trade_dates, position: str) -> int:
    """Index of the earliest / middle / latest observation by trade date (middle = lower median for an even count)."""
    order = sorted(range(len(trade_dates)), key=lambda i: trade_dates[i])
    return order[{"earliest": 0, "mid": (len(order) - 1) // 2, "latest": len(order) - 1}[position]]


def expanding_regimes(series, elevated: float, stress: float, min_history: int) -> dict:
    """series: (time index, value). Cut-offs at t use values strictly BEFORE t; 'unknown' until min_history earlier values exist."""
    seen: list[float] = []
    out = {}
    for t, v in sorted(series):
        if len(seen) < min_history:
            out[t] = "unknown"
        else:
            lo, hi = np.quantile(seen, [elevated, stress])
            out[t] = "stress" if v > hi else "elevated" if v > lo else "normal"
        seen.append(v)
    return out
