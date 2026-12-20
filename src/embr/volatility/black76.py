"""Black-76 pricing helpers (vectorised, NumPy).

Convention (see research/audit/iv_methodology.md):
  * ``F``   forward = matching normalised-expiry futures close
  * ``K``   strike
  * ``T``   time to expiry in years (ACT/365 on normalised-expiry calendar days)
  * ``r``   flat continuously-compounded discount rate; premium is paid upfront, so the
            whole undiscounted Black value is multiplied by ``df = exp(-r T)``
  * ``is_call`` boolean array (True = CE, False = PE)

Functions work on *undiscounted* values unless the name says ``discounted``; the solver works on the
undiscounted scale (premium / df) because bounds and vega are simpler there.
"""
from __future__ import annotations

import numpy as np
from scipy.special import ndtr

SQRT_2PI = np.sqrt(2.0 * np.pi)


def _arrays(*args):
    return np.broadcast_arrays(*(np.asarray(a, dtype=float) for a in args))


def discount_factor(rate, T):
    rate, T = _arrays(rate, T)
    return np.exp(-rate * T)


def intrinsic(F, K, is_call):
    """Undiscounted forward intrinsic value: max(F-K,0) for calls, max(K-F,0) for puts."""
    F, K = _arrays(F, K)
    is_call = np.asarray(is_call, dtype=bool)
    return np.where(is_call, np.maximum(F - K, 0.0), np.maximum(K - F, 0.0))


def upper_bound(F, K, is_call):
    """Undiscounted upper bound: F for calls, K for puts."""
    F, K = _arrays(F, K)
    return np.where(np.asarray(is_call, dtype=bool), F, K)


def _d1_d2(F, K, T, sigma):
    sd = sigma * np.sqrt(T)
    d1 = (np.log(F / K) + 0.5 * sd * sd) / sd
    return d1, d1 - sd


def price(F, K, T, sigma, is_call):
    """Undiscounted Black-76 value. Requires F, K, T, sigma > 0 (caller masks invalid inputs)."""
    F, K, T, sigma = _arrays(F, K, T, sigma)
    is_call = np.asarray(is_call, dtype=bool)
    d1, d2 = _d1_d2(F, K, T, sigma)
    call = F * ndtr(d1) - K * ndtr(d2)
    put = K * ndtr(-d2) - F * ndtr(-d1)
    return np.where(is_call, call, put)


def vega(F, K, T, sigma):
    """Undiscounted vega dPrice/dSigma (identical for calls and puts)."""
    F, K, T, sigma = _arrays(F, K, T, sigma)
    d1, _ = _d1_d2(F, K, T, sigma)
    return F * np.exp(-0.5 * d1 * d1) / SQRT_2PI * np.sqrt(T)


def discounted_price(F, K, T, sigma, is_call, rate):
    return discount_factor(rate, T) * price(F, K, T, sigma, is_call)
