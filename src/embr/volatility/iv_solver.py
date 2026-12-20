"""Vectorised Black-76 implied-volatility solver with explicit status codes.

Method: safeguarded Newton-bisection on the undiscounted scale (bracket ``[sigma_min, sigma_max]``;
a Newton step is taken only when it stays strictly inside the current bracket, otherwise bisect).
Black-76 value is strictly increasing in sigma, so the bracket is always valid once the price has
been checked against the values at ``sigma_min`` and ``sigma_max``.

Bounds are enforced BEFORE solving. Nothing is clipped, repaired or substituted: rows that cannot be
solved get ``iv = NaN`` and a status explaining why.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import black76

OK = "OK"
INVALID_INPUT = "INVALID_INPUT"
BELOW_LOWER_BOUND = "BELOW_LOWER_BOUND"
NO_TIME_VALUE = "NO_TIME_VALUE"
ABOVE_UPPER_BOUND = "ABOVE_UPPER_BOUND"
SIGMA_BELOW_MIN = "SIGMA_BELOW_MIN"
SIGMA_ABOVE_MAX = "SIGMA_ABOVE_MAX"
NO_CONVERGENCE = "NO_CONVERGENCE"
NOT_ELIGIBLE = "NOT_ELIGIBLE"  # set by the pipeline, never by the solver

STATUSES = (OK, INVALID_INPUT, BELOW_LOWER_BOUND, NO_TIME_VALUE, ABOVE_UPPER_BOUND,
            SIGMA_BELOW_MIN, SIGMA_ABOVE_MAX, NO_CONVERGENCE, NOT_ELIGIBLE)


@dataclass(frozen=True)
class SolverConfig:
    sigma_min: float = 1e-4
    sigma_max: float = 5.0
    price_tol: float = 1e-8      # absolute, index points, undiscounted scale (bounds and convergence)
    sigma_tol: float = 1e-12     # bracket width at which bisection stops
    max_iter: int = 100


@dataclass(frozen=True)
class IVResult:
    iv: np.ndarray          # NaN unless status == OK
    status: np.ndarray      # object array of str
    iterations: np.ndarray  # int; 0 when no iteration was needed
    vega: np.ndarray        # discounted vega at the solution (NaN unless OK)
    residual: np.ndarray    # discounted model price at iv minus premium (NaN unless OK)
    discount_factor: np.ndarray
    lower_bound: np.ndarray  # discounted lower bound (NaN for invalid input)
    upper_bound: np.ndarray  # discounted upper bound
    time_value: np.ndarray   # premium - discounted lower bound


def solve_iv(premium, F, K, T, is_call, rate, config: SolverConfig | None = None) -> IVResult:
    cfg = config or SolverConfig()
    premium, F, K, T = (np.atleast_1d(np.asarray(a, dtype=float)) for a in (premium, F, K, T))
    is_call = np.atleast_1d(np.asarray(is_call, dtype=bool))
    rate = np.asarray(rate, dtype=float)
    premium, F, K, T, is_call, rate = np.broadcast_arrays(premium, F, K, T, is_call, rate)
    n = premium.shape[0]

    iv = np.full(n, np.nan)
    status = np.full(n, INVALID_INPUT, dtype=object)
    iters = np.zeros(n, dtype=int)
    vega_out = np.full(n, np.nan)
    resid = np.full(n, np.nan)
    df = np.full(n, np.nan)
    lo_b = np.full(n, np.nan)
    up_b = np.full(n, np.nan)
    tv = np.full(n, np.nan)

    valid = (np.isfinite(premium) & np.isfinite(F) & np.isfinite(K) & np.isfinite(T) & np.isfinite(rate)
             & (premium > 0) & (F > 0) & (K > 0) & (T > 0))
    if not valid.any():
        return IVResult(iv, status, iters, vega_out, resid, df, lo_b, up_b, tv)

    v = np.flatnonzero(valid)
    p, f, k, t, c, r = premium[v], F[v], K[v], T[v], is_call[v], rate[v]
    d = black76.discount_factor(r, t)
    u = p / d                                   # undiscounted target
    lower = black76.intrinsic(f, k, c)
    upper = black76.upper_bound(f, k, c)
    df[v], lo_b[v], up_b[v], tv[v] = d, d * lower, d * upper, p - d * lower

    st = np.full(v.shape[0], OK, dtype=object)
    st[u < lower - cfg.price_tol] = BELOW_LOWER_BOUND
    todo = st == OK
    st[todo & (u >= upper - cfg.price_tol)] = ABOVE_UPPER_BOUND
    todo = st == OK
    st[todo & (u <= lower + cfg.price_tol)] = NO_TIME_VALUE

    todo = np.flatnonzero(st == OK)
    sol = np.full(v.shape[0], np.nan)
    it = np.zeros(v.shape[0], dtype=int)
    if todo.size:
        ft, kt, tt, ct, ut = f[todo], k[todo], t[todo], c[todo], u[todo]
        p_lo = black76.price(ft, kt, tt, cfg.sigma_min, ct)
        p_hi = black76.price(ft, kt, tt, cfg.sigma_max, ct)
        below = ut < p_lo - cfg.price_tol
        above = ut > p_hi + cfg.price_tol
        st[todo[below]] = SIGMA_BELOW_MIN
        st[todo[above]] = SIGMA_ABOVE_MAX
        run = ~(below | above)
        idx = todo[run]
        if idx.size:
            s, n_it, conv = _newton_bisect(f[idx], k[idx], t[idx], c[idx], u[idx], cfg)
            sol[idx], it[idx] = s, n_it
            st[idx[~conv]] = NO_CONVERGENCE

    ok = st == OK
    if ok.any():
        s = sol[ok]
        vv = v[ok]
        model = d[ok] * black76.price(f[ok], k[ok], t[ok], s, c[ok])
        iv[vv] = s
        vega_out[vv] = d[ok] * black76.vega(f[ok], k[ok], t[ok], s)
        resid[vv] = model - p[ok]
    iters[v] = it
    status[v] = st
    return IVResult(iv, status, iters, vega_out, resid, df, lo_b, up_b, tv)


def _newton_bisect(F, K, T, is_call, target, cfg: SolverConfig):
    """Vectorised safeguarded Newton. Returns (sigma, iterations, converged_mask)."""
    n = F.shape[0]
    lo = np.full(n, cfg.sigma_min)
    hi = np.full(n, cfg.sigma_max)
    # Brenner-Subrahmanyam style start from time value, clipped into the bracket.
    tv = np.maximum(target - black76.intrinsic(F, K, is_call), cfg.price_tol)
    sigma = np.clip(np.sqrt(2.0 * np.pi / T) * tv / F, 0.02, 2.0)
    converged = np.zeros(n, dtype=bool)
    iters = np.zeros(n, dtype=int)
    active = np.arange(n)
    for _ in range(cfg.max_iter):
        if active.size == 0:
            break
        s = sigma[active]
        diff = black76.price(F[active], K[active], T[active], s, is_call[active]) - target[active]
        iters[active] += 1
        done = np.abs(diff) <= cfg.price_tol
        # tighten bracket (price is increasing in sigma)
        up = diff > 0
        hi[active] = np.where(up, s, hi[active])
        lo[active] = np.where(~up, s, lo[active])
        done |= (hi[active] - lo[active]) <= cfg.sigma_tol
        converged[active[done]] = True
        keep = ~done
        a = active[keep]
        if a.size == 0:
            active = a
            break
        vg = black76.vega(F[a], K[a], T[a], s[keep])
        with np.errstate(divide="ignore", invalid="ignore"):
            newton = s[keep] - diff[keep] / vg
        inside = np.isfinite(newton) & (newton > lo[a]) & (newton < hi[a])
        sigma[a] = np.where(inside, newton, 0.5 * (lo[a] + hi[a]))
        active = a
    return sigma, iters, converged
