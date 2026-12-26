"""Pure expiry-matched close-to-close realised variance. No database access.

RV = sum of r_d^2 over sessions t < d <= E, r_d = ln(close_d / close_previous_session), annualised by T = (E - t).days / basis.
No demeaning, no forward filling, no bridging, no 252 or 365 multiplier. A horizon is computed completely or not at all.
"""
from __future__ import annotations

import datetime as dt
import math
from bisect import bisect_left, bisect_right

OK = "OK"
INELIGIBLE = "INELIGIBLE_IMPLIED_VARIANCE"
NONPOSITIVE_MATURITY = "NONPOSITIVE_MATURITY"
MISSING_START_PRICE = "MISSING_START_PRICE"
INCOMPLETE_HORIZON = "INCOMPLETE_EXPIRY_HORIZON"
MISSING_SESSION = "MISSING_INDEX_SESSION"
NONPOSITIVE_PRICE = "NONPOSITIVE_INDEX_PRICE"
DUPLICATE_PRICE = "DUPLICATE_INDEX_PRICE"
NO_RETURNS = "NO_FORWARD_RETURNS"


def prepare_series(rows) -> dict:
    """rows: (trade_date, close, prev_close). Keeps EVERY row per date so duplicates stay visible."""
    out: dict[dt.date, list] = {}
    for d, close, prev in rows:
        out.setdefault(d, []).append((close, prev))
    return out


def _bad(x) -> bool:
    return x is not None and not (math.isfinite(x) and x > 0)


def horizon(start: dt.date, expiry: dt.date, sessions: list[dt.date], series: dict, *, basis: float = 365.0, warn_abs_return: float = math.inf,
            warn_prev_close_tol: float = math.inf) -> dict:
    """sessions: sorted expected trading sessions (the repository calendar). series: prepare_series() of ONE index."""
    out = dict(status=OK, failure_reason="", warnings=[], start_close=None, expiry_close=None, n_expected=0, n_observed=0, rv_sum=None, rv_annualised=None,
               rv_volatility=None, maturity_years=(expiry - start).days / basis, max_abs_return=None)

    def fail(status, why=""):
        out.update(status=status, failure_reason=why)
        return out

    if not out["maturity_years"] > 0:
        return fail(NONPOSITIVE_MATURITY)
    dates = sessions[bisect_right(sessions, start):bisect_right(sessions, expiry)]
    out["n_expected"] = len(dates)
    i = bisect_left(sessions, expiry)
    if i >= len(sessions) or sessions[i] != expiry:
        out["warnings"].append("expiry_not_a_session")

    def price(d):
        v = series.get(d)
        if v is None or len(v) != 1 or v[0][0] is None or _bad(v[0][0]):
            return None
        return v[0][0]

    out["start_close"], out["expiry_close"] = price(start), price(expiry)
    path = [start, *dates]
    out["n_observed"] = sum(price(a) is not None and price(b) is not None for a, b in zip(path, path[1:]))

    if start not in series or (len(series[start]) == 1 and series[start][0][0] is None):
        return fail(MISSING_START_PRICE, str(start))
    if not series or expiry > max(series):
        return fail(INCOMPLETE_HORIZON, f"index data ends {max(series)}")
    needed = path if expiry in path else [*path, expiry]
    for status, test in ((DUPLICATE_PRICE, lambda d: len(series.get(d, ())) > 1),
                         (NONPOSITIVE_PRICE, lambda d: d in series and _bad(series[d][0][0])),
                         (MISSING_SESSION, lambda d: d not in series or series[d][0][0] is None)):
        hit = [d for d in needed if test(d)]
        if hit:
            return fail(status, f"{len(hit)} date(s), first {hit[0]}")
    if "expiry_not_a_session" in out["warnings"]:
        return fail(MISSING_SESSION, f"expiry {expiry} is not in the session calendar")
    if not dates:
        return fail(NO_RETURNS)

    returns = []
    for a, b in zip(path, path[1:]):
        r = math.log(price(b) / price(a))
        returns.append(r)
        prev = series[b][0][1]
        if prev is not None and prev > 0 and abs(prev / price(a) - 1.0) > warn_prev_close_tol:
            out["warnings"].append("index_prev_close_mismatch")
        if b.isoweekday() > 5:
            out["warnings"].append("weekend_session_in_horizon")
    total = math.fsum(r * r for r in returns)
    out["max_abs_return"] = max(map(abs, returns))
    if out["max_abs_return"] > warn_abs_return:
        out["warnings"].append("large_abs_return")
    if len(returns) == 1:
        out["warnings"].append("single_return")
    out["warnings"] = sorted(set(out["warnings"]))
    out.update(rv_sum=total, rv_annualised=total / out["maturity_years"], rv_volatility=math.sqrt(total / out["maturity_years"]))
    return out
