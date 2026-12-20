# embR - per-contract IV methodology (Black-76)

**Status: PROPOSED - not frozen.** Set `iv.iv_methodology_frozen: true` in `config/methodology.yaml` after sign-off.
The IV stage refuses to run until then (or until `--allow-unfrozen`, which stamps rows `methodology_frozen = FALSE`).

**Scope of this phase:** per-contract implied volatility for NIFTY and BANKNIFTY only. The discrete variance strip,
constant-maturity IV and any wider-strike (>1%) universe are explicitly out of scope.

## 1. Evidence base (final audit)

| Item | Result |
|---|---|
| Primary sample, 0-0.5% of spot | 35,135 observations, 100% inside theoretical bounds |
| Secondary sample, 0.5-1.0% | 35,072 observations, 99.954% inside bounds; all 16 lower-bound violations are in this band |
| Parity-implied forward vs futures close | median absolute difference 1.48 bps (BANKNIFTY), 1.31 bps (NIFTY) |
| Futures | NIFTY/BANKNIFTY clean (8,151 obs each, all age 0) |
| Caveat | EOD consistency is not proof of executable prices or synchronous option/futures marks |

## 2. Decisions

| # | Topic | Decision |
|---|---|---|
| 1 | Model | Black-76 on the matching normalised-expiry futures. Premium paid upfront, so model price is `df * Black(F, K, T, sigma)`. |
| 2 | Forward | `F` = `research.fut_eod_normalised.close`, joined on ticker, trade_date, `normalised_expiry`. Parity-implied forward stays a diagnostic (agreement 1.3-1.5 bps median). |
| 3 | Rate | Flat, continuously compounded. Base 6%; 5% and 7% stored as `low` / `high` scenarios in the same table. Not a term-structure claim. |
| 4 | Time | `T = (normalised_expiry - trade_date) in calendar days / 365` (ACT/365). Recomputed from `normalised_expiry`; the view's `days_to_expiry` is kept as `dte_raw`. Expiry-day rows (`dte_norm = 0`) are ineligible. Intraday time-of-day is ignored. |
| 5 | Premium | Option `close`. `last` and `settlement_price` are carried as diagnostics only and are never substituted. |
| 6 | Universe | `research.opt_monthly_1m`, NIFTY/BANKNIFTY. `primary` = `abs(K/S - 1) <= 0.5%`, `secondary` = `0.5% < ... <= 1.0%`. Bands are labelled per row and must be reported separately. Rows beyond 1% are not in `res.iv_inputs`. |
| 7 | Eligibility | `dte_norm > 0`, valid CE/PE, matching normalised futures with `close > 0`, `underlying_price > 0`, `strike > 0`, `close > 0`, `volume > 0`, `open_interest > 0`. First failing rule is written to `iv_exclusion_reason`. |
| 8 | Bounds | Checked before solving, undiscounted scale, absolute tolerance `iv_price_tol`. Lower `max(F-K,0)` / `max(K-F,0)`, upper `F` (call) / `K` (put). |
| 9 | Solver | Safeguarded Newton-bisection on `[1e-4, 5.0]`; Newton step accepted only strictly inside the bracket. Vectorised. No clipping or repair. |
| 10 | Output | One row per (run, rate_scenario, instrument_key, trade_date) in `res.iv_contract_daily`; every candidate row kept, with status and flags. |

### Solver statuses

`OK`, `NOT_ELIGIBLE` (pipeline), `INVALID_INPUT`, `BELOW_LOWER_BOUND`, `NO_TIME_VALUE` (premium equals discounted intrinsic within
tolerance, IV not identifiable), `ABOVE_UPPER_BOUND`, `SIGMA_BELOW_MIN`, `SIGMA_ABOVE_MAX`, `NO_CONVERGENCE`.
`iv` is NULL for every status other than `OK`.

### Flags (never delete rows)

`flag_thin_volume`, `flag_close_at_price_floor`, `flag_settle_close_diverge`, `flag_underlying_index_mismatch`,
`flag_dte_norm_differs_raw`, `has_last`, `is_otm_vs_forward`, `parity_flag` (`ok` / `elevated` > 0.1% of spot /
`extreme` > 0.5% of spot / `no_pair`) with `parity_residual` and `parity_residual_pct_spot` (base rate, eligible CE/PE pairs only).
Parity is a pair-level diagnostic: a row without a partner leg is not penalised.

## 3. Reporting rules

- Report NIFTY and BANKNIFTY separately, and `primary` vs `secondary` separately; do not pool bands.
- Report IV for all three rate scenarios before drawing conclusions; the 5%/7% rows are the rate sensitivity.
- ITM rows with small time value have low vega; filter on `is_otm_vs_forward` and `vega` for analysis that needs well-conditioned IV.
- Rows with `parity_flag = 'extreme'` are flagged, not repaired. NIFTY 2020-03-12 (K=9,650) remains an unexplained exception.

## 4. Known limits

- Close prices may not be synchronous with the futures close; positive volume does not guarantee a late-session trade.
- 6% is an approximation; at DTE <= 30 the rate effect on IV is second order but nonzero.
- Historical data is not claimed to be universally clean; this is a candidate universe.

## 5. Repo / database gap to close

`ref.expiry_date_map`, `fut_eod_normalised`, `opt_eod_normalised` and `opt_monthly_1m` exist only in the research DB (built
in the DuckDB GUI); no SQL for them is tracked in this repo, and the tracked `sql/02_canonical/monthly_expiries.sql` differs from the
definition the audit inspected. The IV stage reads the DB views through names in `config/methodology.yaml` and checks their columns
before running. Export their `CREATE VIEW` statements into `sql/02_canonical/` so the pipeline is reproducible from source.
