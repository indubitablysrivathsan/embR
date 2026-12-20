import numpy as np
import pytest

from embr.volatility import black76 as b


def test_known_atm_value():
    # F=K=100, T=1, sigma=20%, df=1: C = F * (2 N(0.1) - 1) = 7.9655674554
    assert b.price(100, 100, 1.0, 0.2, True) == pytest.approx(7.965567455405804, rel=1e-12)


def test_put_call_parity_undiscounted():
    F, K, T, s = 21600.0, 21450.0, 24 / 365, 0.14
    c, p = b.price(F, K, T, s, True), b.price(F, K, T, s, False)
    assert c - p == pytest.approx(F - K, abs=1e-8)


def test_vega_matches_finite_difference():
    F, K, T, s = 100.0, 103.0, 0.25, 0.3
    h = 1e-6
    fd = (b.price(F, K, T, s + h, True) - b.price(F, K, T, s - h, True)) / (2 * h)
    assert b.vega(F, K, T, s) == pytest.approx(fd, rel=1e-6)


def test_price_is_within_bounds_and_monotone_in_sigma():
    F, K, T = 100.0, 95.0, 0.1
    sig = np.linspace(0.01, 3.0, 200)
    for is_call in (True, False):
        px = b.price(F, K, T, sig, is_call)
        assert np.all(np.diff(px) >= -1e-12)
        assert np.all(px >= b.intrinsic(F, K, is_call) - 1e-9)
        assert np.all(px <= b.upper_bound(F, K, is_call) + 1e-9)


def test_discounting():
    assert b.discount_factor(0.06, 1.0) == pytest.approx(np.exp(-0.06))
    assert b.discounted_price(100, 100, 1.0, 0.2, True, 0.06) == pytest.approx(7.965567455405804 * np.exp(-0.06))
