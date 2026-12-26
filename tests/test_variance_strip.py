"""Unit tests of the discrete variance strip. Expected numbers are computed independently (exact fractions / Black-76 recovery), not by calling the code under test."""
import math
from fractions import Fraction

import numpy as np
import pytest

from embr.volatility import black76
from embr.volatility.variance_strip import estimate_strip, parity_forward

NAN = np.nan


def strip(strikes, puts, calls, F=100.0, r=0.0, T=1.0, **kw):
    return estimate_strip(np.array(strikes, float), np.array(puts, float), np.array(calls, float), F, r, T, **kw)


def test_k0_is_highest_listed_strike_at_or_below_forward():
    s = [90, 100, 110]
    p, c = [1.0, 3.0, 5.0], [9.0, 3.0, 2.0]
    assert strip(s, p, c, F=105.0).k0 == 100.0
    assert strip(s, p, c, F=100.0).k0 == 100.0                         # equality counts as 'at or below'
    just_below = strip(s, p, c, F=99.99)
    assert just_below.k0 == 90.0 and just_below.failure_reason == "missing_put_wing"          # K0 = 90: nothing listed below it
    r = strip(s, p, c, F=89.0)
    assert (r.status, r.failure_class, r.failure_reason) == ("failed", "insufficient_data", "no_strike_at_or_below_forward")
    r = strip(s, p, c, F=1000.0)                                        # K0 = 110, no strike above it: structural failure with K0 reported
    assert r.k0 == 110.0 and r.failure_reason == "missing_call_wing"


def test_otm_put_call_selection_ignores_itm_quotes():
    s = [80, 90, 100, 110, 120]
    puts = [0.5, 1.5, 4.0, 900.0, 900.0]                                 # puts above K0 are ITM: must not be used
    calls = [900.0, 900.0, 6.0, 1.5, 0.5]                                # calls below K0 are ITM: must not be used
    r = strip(s, puts, calls)
    assert list(r.strikes) == s and list(r.side) == ["put", "put", "k0", "call", "call"]
    assert list(r.premium) == [0.5, 1.5, 5.0, 1.5, 0.5]
    clean = strip(s, [0.5, 1.5, 4.0, NAN, NAN], [NAN, NAN, 6.0, 1.5, 0.5])
    assert r.variance == clean.variance and (r.n_puts, r.n_calls) == (2, 2)


def test_atm_combination_and_single_leg():
    s = [90, 100, 110]
    r = strip(s, [1.0, 4.0, NAN], [NAN, 6.0, 2.0])
    assert r.premium[1] == 5.0 and not r.k0_single_leg                    # mean of put and call
    r1 = strip(s, [1.0, 4.0, NAN], [NAN, NAN, 2.0])
    assert r1.premium[1] == 4.0 and r1.k0_single_leg and r1.ok            # one usable leg is used and flagged
    r2 = strip(s, [1.0, NAN, NAN], [NAN, NAN, 2.0])
    assert (r2.failure_class, r2.failure_reason) == ("insufficient_data", "no_premium_at_k0")


def test_interior_and_endpoint_strike_weights_with_uneven_gaps():
    r = strip([80, 90, 105, 120], [1.0, 2.0, 5.0, NAN], [NAN, NAN, 5.0, 1.0], F=105.0)
    assert list(r.strikes) == [80, 90, 105, 120]
    assert list(r.delta_k) == [10.0, 12.5, 15.0, 15.0]                    # 90-80; (105-80)/2; (120-90)/2; 120-105
    assert r.weight == pytest.approx(np.array([10 / 6400, 12.5 / 8100, 15 / 11025, 15 / 14400]))
    r2 = strip([80, 90, 100, 110, 120], [1, 2, 3, NAN, NAN], [NAN, NAN, 3, 2, 1])
    assert list(r2.delta_k) == [10.0] * 5


def test_manually_calculable_variance_exact():
    # strikes 90/100/110, F = K0 = 100, T = 1, r = 0, put90 = 1, K0 = mean(3, 5) = 4, call110 = 2; every dK = 10
    r = strip([90, 100, 110], [1.0, 3.0, NAN], [NAN, 5.0, 2.0])
    S = Fraction(10, 8100) * 1 + Fraction(10, 10000) * 4 + Fraction(10, 12100) * 2
    assert r.strip_sum == pytest.approx(float(S), rel=1e-15)
    assert r.variance == pytest.approx(float(2 * S), rel=1e-15) and r.correction == 0.0 and r.term1 == pytest.approx(float(2 * S))
    assert r.implied_vol == pytest.approx(math.sqrt(float(2 * S)))


def test_forward_adjustment_and_rate_and_maturity_scaling():
    base = strip([90, 100, 110], [1.0, 3.0, NAN], [NAN, 5.0, 2.0], F=100.0, T=0.5)
    adj = strip([90, 100, 110], [1.0, 3.0, NAN], [NAN, 5.0, 2.0], F=104.0, T=0.5)
    assert adj.k0 == base.k0 == 100.0 and adj.term1 == base.term1
    assert adj.correction == pytest.approx((104 / 100 - 1) ** 2 / 0.5) and adj.variance == pytest.approx(base.variance - adj.correction)
    withr = strip([90, 100, 110], [1.0, 3.0, NAN], [NAN, 5.0, 2.0], F=100.0, T=0.5, r=0.06)
    assert withr.term1 == pytest.approx(base.term1 * math.exp(0.06 * 0.5))


def test_dense_black76_strip_recovers_the_true_variance():
    F, T, sigma, r = 100.0, 0.1, 0.2, 0.06
    K = np.arange(30, 300.01, 0.5)
    df = math.exp(-r * T)
    puts = df * black76.price(F, K, T, sigma, False)
    calls = df * black76.price(F, K, T, sigma, True)
    res = estimate_strip(K, puts, calls, F, r, T)
    assert res.ok and res.variance == pytest.approx(sigma ** 2, rel=2e-3)    # discretisation error only
    # forward away from a listed strike exercises the correction term
    res2 = estimate_strip(K, puts, calls, 100.0, r, T)
    assert res2.k0 == 100.0
    F2 = 100.3
    puts2 = df * black76.price(F2, K, T, sigma, False)
    calls2 = df * black76.price(F2, K, T, sigma, True)
    res3 = estimate_strip(K, puts2, calls2, F2, r, T)
    assert res3.k0 == 100.0 and res3.correction > 0 and res3.variance == pytest.approx(sigma ** 2, rel=3e-3)


def test_missing_put_or_call_wings_and_minimum_strikes():
    s = [90, 100, 110]
    assert strip(s, [NAN, 4.0, NAN], [NAN, 4.0, 2.0]).failure_reason == "missing_put_wing"
    assert strip(s, [1.0, 4.0, NAN], [NAN, 4.0, NAN]).failure_reason == "missing_call_wing"
    r = strip(s, [1.0, 4.0, NAN], [NAN, 4.0, 2.0], min_strikes_total=5)
    assert (r.failure_class, r.failure_reason, r.n_puts, r.n_calls) == ("insufficient_data", "insufficient_strike_count", 1, 1)
    assert strip(s, [1.0, 4.0, NAN], [NAN, 4.0, 2.0], min_strikes_total=3).ok


def test_duplicate_or_unsorted_strikes_fail_without_computing():
    for strikes in ([90, 100, 100, 110], [90, 110, 100], [0, 100, 110], [90, NAN, 110]):
        r = strip(strikes, [1.0] * len(strikes), [1.0] * len(strikes))
        assert (r.status, r.failure_class, r.failure_reason) == ("failed", "invalid_input", "duplicate_or_invalid_strikes")
    assert strip([90, 100, 110], [1.0, 1.0], [1.0, 1.0, 1.0]).failure_reason == "array_length_mismatch"


def test_invalid_or_missing_premiums_are_unusable_not_repaired():
    s = [80, 90, 100, 110, 120]
    good = strip(s, [1.0, 2.0, 3.0, NAN, NAN], [NAN, NAN, 3.0, 2.0, 1.0])
    for bad in (0.0, -1.0, NAN, np.inf):
        r = strip(s, [bad, 2.0, 3.0, NAN, NAN], [NAN, NAN, 3.0, 2.0, 1.0])
        assert r.ok and list(r.strikes) == [90, 100, 110, 120] and r.n_puts == 1       # the 80 put is skipped, nothing is substituted
        assert r.strip_sum != good.strip_sum
    allbad = strip(s, [0.0, -2.0, NAN, NAN, NAN], [NAN, NAN, 3.0, 2.0, 1.0])
    assert allbad.failure_reason == "missing_put_wing"


def test_expiry_day_nonpositive_maturity_and_invalid_inputs():
    args = ([90, 100, 110], [1.0, 3.0, NAN], [NAN, 5.0, 2.0])
    for T in (0.0, -0.1, NAN):
        r = strip(*args, T=T)
        assert (r.status, r.failure_class, r.failure_reason) == ("failed", "invalid_input", "nonpositive_maturity")
    for F in (NAN, 0.0, -5.0):
        assert strip(*args, F=F).failure_reason == "invalid_forward"
    assert strip(*args, r=NAN).failure_reason == "invalid_rate"


def test_negative_variance_is_a_mathematical_failure_with_the_raw_value_kept():
    # F far above K0 with tiny premiums: the forward correction exceeds the strip sum
    r = strip([100, 110, 120], [0.01, 0.05, NAN], [NAN, 0.05, 0.01], F=119.9, T=0.25)
    assert r.k0 == 110.0 and (r.status, r.failure_class, r.failure_reason) == ("failed", "mathematical", "nonpositive_variance")
    assert r.variance_raw < 0 and math.isnan(r.variance) and math.isnan(r.implied_vol)
    assert r.variance_raw == pytest.approx(r.term1 - r.correction) and r.n_strikes == 3          # strip is retained for diagnosis


def test_parity_forward_diagnostic():
    s = [90.0, 100.0, 110.0]
    # C - P = 0 at 100 => F_p = 100; e^{rT} scales a non-zero difference
    assert parity_forward(s, [1.0, 4.0, 11.0], [11.0, 4.0, 1.0], 0.06, 0.5) == 100.0
    fp = parity_forward(s, [1.0, 3.0, 11.0], [11.0, 4.0, 1.0], 0.06, 0.5)
    assert fp == pytest.approx(100.0 + math.exp(0.03) * 1.0)
    assert math.isnan(parity_forward(s, [NAN] * 3, [1.0] * 3, 0.0, 1.0))


def test_deterministic_and_does_not_mutate_inputs():
    s, p, c = np.array([90.0, 100.0, 110.0]), np.array([1.0, 3.0, NAN]), np.array([NAN, 5.0, 2.0])
    before = (s.copy(), p.copy(), c.copy())
    a = estimate_strip(s, p, c, 100.0, 0.06, 0.25)
    b = estimate_strip(s, p, c, 100.0, 0.06, 0.25)
    assert a.variance == b.variance and np.array_equal(a.contribution, b.contribution)
    assert all(np.array_equal(x, y, equal_nan=True) for x, y in zip(before, (s, p, c)))


def test_k0_policy_two_leg_requires_both_legs_and_any_keeps_single_leg():
    s = [90, 100, 110]
    both = strip(s, [1.0, 4.0, NAN], [NAN, 6.0, 2.0], k0_policy="two_leg")
    assert both.ok and both.premium[1] == 5.0 and not both.k0_single_leg
    assert both.variance == strip(s, [1.0, 4.0, NAN], [NAN, 6.0, 2.0]).variance          # identical to the default when both legs exist
    one = strip(s, [1.0, 4.0, NAN], [NAN, NAN, 2.0], k0_policy="two_leg")
    assert (one.status, one.failure_class, one.failure_reason, one.k0_single_leg) == ("failed", "insufficient_data", "no_two_leg_premium_at_k0", True)
    assert strip(s, [1.0, 4.0, NAN], [NAN, NAN, 2.0], k0_policy="any").ok                 # single-leg K0 is a separate, flagged policy
    assert strip(s, [1.0, 4.0, NAN], [NAN, 6.0, 2.0], k0_policy="bogus").failure_reason == "invalid_k0_policy"
