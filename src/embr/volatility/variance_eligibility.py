"""Pure eligibility rules for the variance research universe. No database access and no change to any estimate.

Two independent questions per chain and wing threshold: did the estimator succeed (wing side, reported with its ORIGINAL status and reason),
and are the K0 legs usable (positive close and enough volume on BOTH legs)? A chain is eligible only if T > 0 and both hold.
"""
from __future__ import annotations

import math


def _num(x) -> float:
    return math.nan if x is None else float(x)


def k0_exclusion(put_close, put_volume, call_close, call_volume, min_volume: float) -> str:
    """'' = the K0 legs qualify. A missing volume counts as zero."""
    pc, cc = _num(put_close), _num(call_close)
    priced_p, priced_c = pc > 0, cc > 0
    if not (priced_p and priced_c):
        return "k0_missing_both_legs" if not (priced_p or priced_c) else "k0_missing_put" if not priced_p else "k0_missing_call"
    pv, cv = (0.0 if math.isnan(v) else v for v in (_num(put_volume), _num(call_volume)))
    low_p, low_c = pv < min_volume, cv < min_volume
    if low_p and low_c:
        return "k0_both_below_min_volume"
    return "k0_put_below_min_volume" if low_p else "k0_call_below_min_volume" if low_c else ""


def classify(maturity_years, status: str, failure_reason, k0_reason: str) -> dict:
    """status is the pilot's own value ('ok' is lowercase). exclusion_reason is the first applicable; all_reasons keeps every one."""
    positive = _num(maturity_years) > 0
    estimator_ok = status == "ok"
    reasons = []
    if not positive:
        reasons.append("nonpositive_maturity")
    elif not estimator_ok:
        reasons.append(f"estimator:{failure_reason}")
    if k0_reason:
        reasons.append(k0_reason)
    return dict(positive_maturity=positive, estimator_ok=estimator_ok, k0_eligible=not k0_reason, eligible=positive and estimator_ok and not k0_reason,
                exclusion_reason=reasons[0] if reasons else "", all_reasons="|".join(reasons))
