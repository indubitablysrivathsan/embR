# embR - model-free implied variance estimator: PILOT

**Pilot research implementation. Not production methodology. Not an India VIX replication.** It exists to answer: do the historical option strips produce stable,
interpretable per-expiry variance estimates, and how sensitive are they to liquidity and truncation? Frozen IV v1.0.0 (`config/methodology.yaml`, `res.iv_*`, the archived baseline)
and the normalised source views are not modified; the pilot has its own config, code, tables (`res.vp_*`), outputs and tests.

## 1. Estimator

For each ticker x trade date x normalised expiry x scenario (volume threshold x rate):

    sigma^2 = (2 e^{rT} / T) * SUM_i (dK_i / K_i^2) Q(K_i)  -  (1/T) (F/K0 - 1)^2,        IV = sqrt(sigma^2)

| Element | Convention |
|---|---|
| Forward F | Normalised futures close (frozen baseline). Parity-implied forward `K* + e^{rT}(C-P)` at the strike with the smallest abs(C-P) is a **diagnostic only**; the variance recomputed with it is stored (`variance_parity_forward`) and never replaces the baseline. |
| K0 | Highest **listed** strike <= F. "Listed" does not depend on liquidity, so K0 is identical across volume scenarios. No listed strike <= F is a failure. |
| Q | Option **close**. OTM put for K < K0, OTM call for K > K0, **mean of put and call at K0**; if only one leg is usable it is used and flagged (`k0_single_leg`); neither = failure. A premium that is NULL, non-finite or <= 0 is unusable (never repaired, never interpolated). |
| dK | Interior: (K_{i+1} - K_{i-1})/2. Endpoints: K_2 - K_1 and K_n - K_{n-1}. Neighbours are the **included** strikes, so a missing strike widens dK; nothing is filled. |
| T | `(expiry date - trade date) in calendar days / 365`. Observation and settlement are both taken at 15:30 IST (EOD close; NSE expiry-day close), so only dates matter. Expiry-day observations have T = 0 and **fail as nonpositive_maturity** (kept, classified). |
| Rate | Flat continuously compounded: base 6%, scenarios 5% and 7%. |
| Trading-session DTE | Carried as a diagnostic (`dte_sessions`, `dte_group`); it is **not** the annualisation convention. Scheduled (unobserved) sessions therefore never change T; they are flagged (`scheduled_sessions_in_dte`). |
| Scenarios | Volume thresholds 0, 1, 10, 100, 1000 (0 = close > 0 only) x 3 rates. Thresholds are sensitivity scenarios; **no threshold is preferred**. |

**Failure classes** (results, never dropped): `invalid_input` (invalid_forward, nonpositive_maturity, invalid_rate, duplicate_or_invalid_strikes, duplicate_contract),
`insufficient_data` (no_strike_at_or_below_forward, no_premium_at_k0, missing_put_wing, missing_call_wing, insufficient_strike_count), `mathematical` (nonpositive_variance,
nonfinite_variance; the raw value is kept in `variance_raw`). Hard structural requirement only: one OTM put, K0 and one OTM call (`vp_min_strikes_total` = 3).

**Quality warnings** (documented diagnostics, never filters): `few_strikes`, `large_strike_gap`, `narrow_wing`, `asymmetric_wings`, `stale_like_prices` (unchanged close on zero volume vs the previous session),
`k0_single_leg`, `forward_differs_from_parity`, `scheduled_sessions_in_dte`. Thresholds are in `config/variance_pilot.yaml` and are not validated cut-offs.

## 2. Files

Added: `config/variance_pilot.yaml`; `src/embr/volatility/variance_strip.py` (pure estimator); `src/embr/research/variance_pilot.py` (pipeline);
`src/embr/research/variance_pilot_summary.py` (generated observations); `scripts/run_variance_pilot.py`; `sql/07_variance_pilot/10_checks.sql`;
`tests/test_variance_strip.py`; `tests/test_variance_pilot.py`; this document.
Modified: `src/embr/config.py` (optional `variance_pilot.yaml`, additive; hash unchanged when the file is absent).

## 3. Run

    python -m pytest -q
    python scripts/run_variance_pilot.py                        # needs variance_audit.yaml pair = null/null; rebuilds res.va_* (all history)
    python scripts/run_variance_pilot.py --reuse-audit-tables   # reuse an existing all-history res.va_*

Output folder `research/audit/variance_pilot_<run_id>/`; table `res.vp_chain_results` (all scenarios, one row per chain x threshold x rate).

## 4. Outputs

| File | Content |
|---|---|
| `VP_validation.csv` | Hard checks (abort on failure): unique keys, nothing dropped, ok => positive finite variance, failures classified, T = days/365, expiry-day failures, strike counts and structural failures nested across thresholds. |
| `VP_status_summary`, `VP_failure_summary`, `VP_failure_examples`, `VP_warning_summary` | Validity, failure reasons (with the latest example of each), warnings. |
| `VP_variance_distribution`, `VP_cycle_summary`, `VP_yearly_validity` | Level and validity by DTE group, cycle, year. |
| `VP_liquidity_sensitivity` | Every threshold pair: difference of iv, attrition (ok at a, failed at b). |
| `VP_rate_sensitivity`, `VP_forward_diagnostic` | 5%/7% vs 6%; futures vs parity forward in bps and in iv. |
| `VP_truncation_sensitivity`, `VP_contribution_summary`, `VP_gap_wing_diagnostics` | Share of the strip sum beyond 5% / 10% of F, put/K0/call split, gaps, wing reach, warning counts. |
| `VP_role_comparison`, `VP_ticker_comparison`, `VP_stability`, `VP_iv_context` | Next vs current maturity, NIFTY vs BANKNIFTY (never pooled), consecutive-session changes, comparison with the frozen near-ATM Black-76 iv (skipped if the baseline table is absent). |
| `VP_strike_detail.csv` | Every strike of one representative chain per ticker and role at all thresholds: premium, volumes, dK, dK/K^2, contribution, cumulative sum, totals. The variance can be rebuilt by hand from these rows alone (a test does it). |
| `VP_FINDINGS_DRAFT.md` | Generated **observations** only; conclusions are left to the reviewer. |

Every group is flagged `low_sample` below `vp_min_chains_group` (cycle cells: `vp_min_chains_cycle`).

## 5. Tests (115 in the suite)

`test_variance_strip.py` (14): K0 rule, OTM selection (ITM quotes ignored), ATM mean and single leg, interior/endpoint weights with uneven gaps, an exact hand calculation with fractions,
forward correction and rate scaling, dense Black-76 strip recovering sigma^2 (within 0.2-0.3%), missing wings, minimum strikes, duplicates/unsorted, invalid premiums, T <= 0, invalid forward/rate,
negative variance (mathematical failure, raw value kept), parity forward, determinism and no input mutation. `test_variance_pilot.py` (12): numbers against an independent reference at every threshold for
both tickers, nothing dropped, expiry-day failures kept, liquidity scenarios and attrition, warnings as diagnostics, strike-detail reconstruction, scheduled-session flags with T unchanged,
duplicate contracts, source tables unchanged, byte-identical re-runs, scope guards and `--reuse-audit-tables`, optional IV context. Mutating K0, the correction sign, endpoint weights and OTM selection each fails tests.

## 6. Unresolved methodological decisions (need review before any conclusion)

1. **Premium = close, not a bid/ask mid.** Far-OTM closes can be stale; `stale_like_prices` is a proxy. A mid-based version needs quote data this dataset may not have.
2. **No truncation rule.** VIX-style procedures stop at consecutive zero bids; here every usable OTM strike is included, even disconnected ones, and dK spans gaps. Gap and wing effects are measured (G/VP diagnostics), not corrected.
3. **K0 definition:** highest listed strike <= F (liquidity independent) versus highest strike with both legs usable. The first keeps scenarios comparable; the second would lower single-leg cases.
4. **One-sided or two-strike strips are failures,** not partial estimates (`vp_min_strikes_total` = 3). Whether to allow one-sided strips with explicit truncation error bounds is a later question.
5. **T convention:** calendar days/365 at 15:30 on both dates. Expiry-day observations are excluded by construction; a half-day or intraday convention is not modelled.
6. **Rate** is a flat 6% with +/-1% sensitivity, not a curve.
7. **Warning thresholds** (10 strikes, 2% gap, 5% wing, 25% stale, 10 bps forward difference) are documentation aids, not validated.
8. Scheduled sessions and the Muhurat assumption (feasibility audit) still apply to `dte_sessions`, not to T.
9. The pilot rebuilds `res.va_*` unless told to reuse them; results are only as valid as those audit tables (all-history universe).
10. Not done by design: constant-maturity interpolation, realised variance, variance risk premium, a preferred liquidity cutoff, India VIX comparison.
