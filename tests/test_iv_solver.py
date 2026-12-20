import numpy as np
import pytest

from embr.volatility import black76 as b
from embr.volatility import iv_solver as s
from embr.volatility.iv_solver import solve_iv


def _grid():
    F = 21600.0
    K = F * (1 + np.array([-0.01, -0.005, 0.0, 0.005, 0.01]))
    T = np.array([1, 3, 7, 14, 30]) / 365.0
    sig = np.array([0.08, 0.12, 0.2, 0.4, 0.9])
    KK, TT, SS = np.meshgrid(K, T, sig, indexing="ij")
    return F, KK.ravel(), TT.ravel(), SS.ravel()


@pytest.mark.parametrize("is_call", [True, False])
@pytest.mark.parametrize("rate", [0.0, 0.05, 0.06, 0.07])
def test_round_trip_recovers_sigma(is_call, rate):
    F, K, T, sig = _grid()
    prem = b.discounted_price(F, K, T, sig, is_call, rate)
    res = s.solve_iv(prem, F, K, T, is_call, rate)
    ok = res.status == s.OK
    assert ok.mean() > 0.9
    # the hard cases (price at/below intrinsic after discounting) must be classified, never silently solved
    assert set(res.status[~ok]) <= {s.NO_TIME_VALUE, s.BELOW_LOWER_BOUND}
    well_posed = ok & (res.vega > 1e-3)
    assert np.allclose(res.iv[well_posed], sig[well_posed], atol=1e-6)
    assert np.all(np.abs(res.residual[ok]) <= 1e-7)


def test_status_codes():
    F, T, r = 21600.0, 24 / 365, 0.06
    df = np.exp(-r * T)
    itm, atm = 21500.0, 21600.0
    #            below-lb          no-tv        above-ub        invalid: 0, <0, nan     sigma<min (ATM)  sigma>max (ATM)   ordinary
    prem = np.array([df * 100 * .99, df * 100, df * F * 1.01, 0.0, -1.0, np.nan, df * 0.05,       df * F * 0.9,     df * 100 + 200.0])
    K = np.array([itm, itm, itm, itm, itm, itm, atm, atm, itm])
    res = solve_iv(prem, F, K, T, True, r)
    assert list(res.status) == [s.BELOW_LOWER_BOUND, s.NO_TIME_VALUE, s.ABOVE_UPPER_BOUND, s.INVALID_INPUT,
                                s.INVALID_INPUT, s.INVALID_INPUT, s.SIGMA_BELOW_MIN, s.SIGMA_ABOVE_MAX, s.OK]
    assert np.isnan(res.iv[:-1]).all() and np.isfinite(res.iv[-1])


def test_invalid_inputs_are_masked_not_raised():
    res = s.solve_iv([10.0, 10.0, 10.0, 10.0], [100.0, -1.0, 100.0, 100.0], [100.0, 100.0, 0.0, 100.0],
                     [0.1, 0.1, 0.1, 0.0], True, 0.06)
    assert list(res.status) == [s.OK, s.INVALID_INPUT, s.INVALID_INPUT, s.INVALID_INPUT]


def test_bounds_are_reported_and_time_value_signed():
    F, K, T, r = 100.0, 90.0, 0.1, 0.06
    df = np.exp(-r * T)
    res = s.solve_iv(df * 10.0 + 3.0, F, K, T, True, r)
    assert res.lower_bound[0] == pytest.approx(df * 10.0)
    assert res.upper_bound[0] == pytest.approx(df * 100.0)
    assert res.time_value[0] == pytest.approx(3.0)


def test_vectorised_matches_scalar_and_handles_per_row_rate():
    F, K, T, sig = _grid()
    prem = b.discounted_price(F, K, T, sig, True, 0.06)
    full = s.solve_iv(prem, F, K, T, True, 0.06)
    for i in (0, 17, 50, 100, len(K) - 1):
        one = s.solve_iv(prem[i], F, K[i], T[i], True, 0.06)
        assert one.status[0] == full.status[i]
        if full.status[i] == s.OK:
            assert one.iv[0] == pytest.approx(full.iv[i], abs=1e-9)
    rates = np.where(np.arange(len(K)) % 2 == 0, 0.05, 0.07)
    prem_r = b.discounted_price(F, K, T, sig, True, rates)
    res = s.solve_iv(prem_r, F, K, T, True, rates)
    ok = (res.status == s.OK) & (res.vega > 1e-3)
    assert np.allclose(res.iv[ok], sig[ok], atol=1e-6)


def test_rate_sensitivity_is_small_for_short_tenor():
    F, K, T = 21600.0, 21600.0, 24 / 365
    prem = b.discounted_price(F, K, T, 0.14, True, 0.06)
    lo = s.solve_iv(prem, F, K, T, True, 0.05).iv[0]
    hi = s.solve_iv(prem, F, K, T, True, 0.07).iv[0]
    assert abs(hi - lo) < 1e-3  # ~ 0.0001 vol points for a 3-4 week ATM option
