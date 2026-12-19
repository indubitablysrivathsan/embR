"""Put-call-parity forward estimation (building block only; no IV model yet)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class ForwardEstimate:
    forward: float
    n_pairs: int
    strikes_used: tuple[float, ...]


def implied_forward(
    strikes: np.ndarray, call: np.ndarray, put: np.ndarray, rate: float = 0.0, tau: float = 0.0, n_pairs: int = 1
) -> ForwardEstimate:
    """F = K + exp(rate*tau) * (C - P), averaged over the ``n_pairs`` strikes with smallest |C - P|.

    ``call``/``put`` must be same-strike prices. Pairs with non-finite values are dropped.
    """
    k, c, p = (np.asarray(a, dtype=float) for a in (strikes, call, put))
    if not (k.shape == c.shape == p.shape):
        raise ValueError("strikes, call and put must have the same shape")
    ok = np.isfinite(k) & np.isfinite(c) & np.isfinite(p)
    if not ok.any():
        raise ValueError("no valid strike with both call and put prices")
    k, c, p = k[ok], c[ok], p[ok]
    diff = c - p
    idx = np.argsort(np.abs(diff), kind="stable")[: max(1, n_pairs)]
    fwd = k[idx] + np.exp(rate * tau) * diff[idx]
    return ForwardEstimate(float(fwd.mean()), len(idx), tuple(float(x) for x in k[idx]))
