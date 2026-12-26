"""Discrete model-free implied variance strip (pilot). Pure NumPy; no database access.

    sigma^2 = (2 e^{rT} / T) * sum_i (dK_i / K_i^2) Q(K_i)  -  (1/T) * (F/K0 - 1)^2

Conventions (see config/variance_pilot.yaml and research/audit/variance_pilot.md):
  * ``strikes`` are the LISTED strikes of one chain (sorted, unique); ``put_q`` / ``call_q`` hold the usable premium for each strike or NaN.
    A premium that is NaN, non-finite or <= 0 is treated as unusable (never repaired, never interpolated).
  * K0 = highest listed strike <= F (independent of which premiums are usable, so liquidity scenarios share K0).
    ``k0_policy='any'`` uses the usable K0 leg(s) (mean of two, a single leg is flagged); ``'two_leg'`` requires both K0 legs.
    Which K0 legs are usable is decided by the caller (e.g. K0 legs may be exempted from a wing volume filter).
  * Q(K) = put for K < K0, call for K > K0, mean(put, call) at K0 (a single usable leg is used and flagged).
  * dK_i uses the neighbouring INCLUDED strikes: (K_{i+1} - K_{i-1}) / 2 inside, K_2 - K_1 and K_n - K_{n-1} at the ends.
  * T is supplied by the caller in years; T <= 0 (including expiry-day observations) fails as ``nonpositive_maturity``.
Failures are classified: ``invalid_input``, ``insufficient_data`` or ``mathematical``; they are results, not exceptions.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

OK, FAILED = "ok", "failed"
INVALID_INPUT, INSUFFICIENT_DATA, MATHEMATICAL = "invalid_input", "insufficient_data", "mathematical"
EMPTY = np.empty(0)

# When several failure conditions hold for one chain, the reason reported is the FIRST in this order (the order the checks run in).
# duplicate_contract is raised by the pipeline before the estimator is called. Each reason stays distinct; none is merged.
FAILURE_PRECEDENCE = (
    "duplicate_contract", "invalid_forward", "nonpositive_maturity", "invalid_rate", "duplicate_or_invalid_strikes", "array_length_mismatch",
    "no_strike_at_or_below_forward", "no_premium_at_k0", "invalid_k0_policy", "no_two_leg_premium_at_k0", "missing_put_wing", "missing_call_wing",
    "insufficient_strike_count", "nonfinite_variance", "nonpositive_variance",
)


@dataclass(frozen=True)
class StripResult:
    status: str
    failure_class: str | None
    failure_reason: str | None
    forward: float
    rate: float
    maturity_years: float
    k0: float = math.nan
    k0_single_leg: bool = False
    n_strikes: int = 0
    n_puts: int = 0
    n_calls: int = 0
    strip_sum: float = math.nan       # sum_i dK_i / K_i^2 * Q_i
    term1: float = math.nan           # 2 e^{rT} / T * strip_sum
    correction: float = math.nan      # (F/K0 - 1)^2 / T
    variance_raw: float = math.nan    # term1 - correction, kept even when not positive
    variance: float = math.nan        # = variance_raw when status is ok
    n_stale_like: int = 0
    strikes: np.ndarray = field(default_factory=lambda: EMPTY)
    side: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=object))
    premium: np.ndarray = field(default_factory=lambda: EMPTY)
    delta_k: np.ndarray = field(default_factory=lambda: EMPTY)
    weight: np.ndarray = field(default_factory=lambda: EMPTY)         # dK / K^2
    contribution: np.ndarray = field(default_factory=lambda: EMPTY)   # weight * Q
    stale_like: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=bool))

    @property
    def ok(self) -> bool:
        return self.status == OK

    @property
    def implied_vol(self) -> float:
        return math.sqrt(self.variance) if self.ok else math.nan


def _usable(q) -> np.ndarray:
    q = np.asarray(q, dtype=float)
    return np.where(np.isfinite(q) & (q > 0), q, np.nan)


def _fail(cls, reason, forward, rate, T, **kw) -> StripResult:
    return StripResult(FAILED, cls, reason, float(forward), float(rate), float(T), **kw)


def listed_strikes_are_valid(strikes: np.ndarray) -> bool:
    return strikes.size > 0 and bool(np.all(np.isfinite(strikes)) and np.all(strikes > 0) and np.all(np.diff(strikes) > 0))


def estimate_strip(strikes, put_q, call_q, forward: float, rate: float, maturity_years: float, *, min_strikes_total: int = 3,
                   put_stale=None, call_stale=None, k0_policy: str = "any") -> StripResult:
    strikes = np.asarray(strikes, dtype=float)
    F, r, T = float(forward), float(rate), float(maturity_years)
    if not (math.isfinite(F) and F > 0):
        return _fail(INVALID_INPUT, "invalid_forward", F, r, T)
    if not (math.isfinite(T) and T > 0):
        return _fail(INVALID_INPUT, "nonpositive_maturity", F, r, T)
    if not math.isfinite(r):
        return _fail(INVALID_INPUT, "invalid_rate", F, r, T)
    if not listed_strikes_are_valid(strikes):
        return _fail(INVALID_INPUT, "duplicate_or_invalid_strikes", F, r, T)
    n = strikes.size
    pq, cq = _usable(put_q), _usable(call_q)
    ps = np.zeros(n, dtype=bool) if put_stale is None else np.asarray(put_stale, dtype=bool)
    cs = np.zeros(n, dtype=bool) if call_stale is None else np.asarray(call_stale, dtype=bool)
    if not (pq.size == cq.size == ps.size == cs.size == n):
        return _fail(INVALID_INPUT, "array_length_mismatch", F, r, T)

    i0 = int(np.searchsorted(strikes, F, side="right")) - 1
    if i0 < 0:
        return _fail(INSUFFICIENT_DATA, "no_strike_at_or_below_forward", F, r, T)
    k0 = float(strikes[i0])
    have_p, have_c = np.isfinite(pq[i0]), np.isfinite(cq[i0])
    if not (have_p or have_c):
        return _fail(INSUFFICIENT_DATA, "no_premium_at_k0", F, r, T, k0=k0)
    if k0_policy not in ("any", "two_leg"):
        return _fail(INVALID_INPUT, "invalid_k0_policy", F, r, T, k0=k0)
    if k0_policy == "two_leg" and not (have_p and have_c):          # both K0 legs must carry a usable premium
        return _fail(INSUFFICIENT_DATA, "no_two_leg_premium_at_k0", F, r, T, k0=k0, k0_single_leg=True)
    q0 = 0.5 * (pq[i0] + cq[i0]) if (have_p and have_c) else (pq[i0] if have_p else cq[i0])
    single_leg = not (have_p and have_c)

    lo = np.flatnonzero(np.isfinite(pq[:i0]))
    hi = i0 + 1 + np.flatnonzero(np.isfinite(cq[i0 + 1:]))
    if lo.size == 0:
        return _fail(INSUFFICIENT_DATA, "missing_put_wing", F, r, T, k0=k0, k0_single_leg=single_leg, n_calls=int(hi.size))
    if hi.size == 0:
        return _fail(INSUFFICIENT_DATA, "missing_call_wing", F, r, T, k0=k0, k0_single_leg=single_leg, n_puts=int(lo.size))
    if lo.size + hi.size + 1 < min_strikes_total:
        return _fail(INSUFFICIENT_DATA, "insufficient_strike_count", F, r, T, k0=k0, k0_single_leg=single_leg, n_puts=int(lo.size), n_calls=int(hi.size))

    K = np.concatenate([strikes[lo], [k0], strikes[hi]])
    Q = np.concatenate([pq[lo], [q0], cq[hi]])
    side = np.array(["put"] * lo.size + ["k0"] + ["call"] * hi.size, dtype=object)
    stale0 = (have_p and ps[i0]) or (have_c and cs[i0])
    stale = np.concatenate([ps[lo], [stale0], cs[hi]])
    dk = np.empty(K.size)
    dk[1:-1] = (K[2:] - K[:-2]) / 2.0
    dk[0], dk[-1] = K[1] - K[0], K[-1] - K[-2]
    weight = dk / (K * K)
    contrib = weight * Q
    S = float(contrib.sum())
    term1 = 2.0 * math.exp(r * T) / T * S
    corr = (F / k0 - 1.0) ** 2 / T
    var = term1 - corr
    common = dict(k0=k0, k0_single_leg=single_leg, n_strikes=int(K.size), n_puts=int(lo.size), n_calls=int(hi.size), strip_sum=S, term1=term1,
                  correction=corr, variance_raw=var, n_stale_like=int(stale.sum()), strikes=K, side=side, premium=Q, delta_k=dk,
                  weight=weight, contribution=contrib, stale_like=stale)
    if not math.isfinite(var):
        return _fail(MATHEMATICAL, "nonfinite_variance", F, r, T, **common)
    if var <= 0:
        return _fail(MATHEMATICAL, "nonpositive_variance", F, r, T, **common)
    return StripResult(OK, None, None, F, r, T, variance=var, **common)


def parity_forward(strikes, put_q, call_q, rate: float, maturity_years: float) -> float:
    """Parity-implied forward (diagnostic): K* + e^{rT} (C - P) at the strike with the smallest |C - P| among strikes with both legs usable (ties: lowest strike)."""
    strikes = np.asarray(strikes, dtype=float)
    pq, cq = _usable(put_q), _usable(call_q)
    both = np.isfinite(pq) & np.isfinite(cq)
    if not both.any() or not (math.isfinite(rate) and math.isfinite(maturity_years)):
        return math.nan
    idx = np.flatnonzero(both)
    j = idx[int(np.argmin(np.abs(cq[idx] - pq[idx])))]          # argmin returns the first minimum = lowest strike
    return float(strikes[j] + math.exp(rate * maturity_years) * (cq[j] - pq[j]))
