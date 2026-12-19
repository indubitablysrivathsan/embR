import numpy as np
import pytest

from embr.volatility.forward import implied_forward


def test_forward_recovered_from_parity():
    F, r, tau = 100.0, 0.05, 0.1
    k = np.array([90.0, 95.0, 100.0, 105.0, 110.0])
    c = np.array([11.0, 7.0, 4.0, 2.0, 1.0])
    p = c - (F - k) * np.exp(-r * tau)
    est = implied_forward(k, c, p, rate=r, tau=tau, n_pairs=3)
    assert est.forward == pytest.approx(F)


def test_nan_pairs_dropped_and_errors():
    k = np.array([100.0, 105.0])
    est = implied_forward(k, np.array([np.nan, 3.0]), np.array([1.0, 3.5]))
    assert est.strikes_used == (105.0,) and est.forward == pytest.approx(104.5)
    with pytest.raises(ValueError):
        implied_forward(k, np.array([np.nan, np.nan]), np.array([1.0, 1.0]))
