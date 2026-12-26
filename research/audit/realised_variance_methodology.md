# Expiry-matched realised variance: DRAFT (not frozen until the real-data audit is complete)

Settings: `config/realised_variance.yaml`. Ex-post and descriptive: not an ex-ante risk premium, and no claim about trading profit.

## Definition
- Prices: `canon.idx_eod.close`, NIFTY and BANKNIFTY. Sessions: `res.va_calendar`.
- r_d = ln(close_d / close of the previous session); RV sum over t < d <= E; annualised by (E - t).days / 365. No demeaning, no 252.
- variance_spread = implied_variance - realised_variance_annualised (primary); volatility_spread is secondary.
- Implied values: frozen run 20261226T111249Z-9518, policy vpf_candidate_w10_k0traded, volume 10. The counts in the config must match exactly.

## Statuses
Precedence: NONPOSITIVE_MATURITY, INELIGIBLE_IMPLIED_VARIANCE, then the horizon: MISSING_START_PRICE, INCOMPLETE_EXPIRY_HORIZON, DUPLICATE_INDEX_PRICE,
NONPOSITIVE_INDEX_PRICE, MISSING_INDEX_SESSION, NO_FORWARD_RETURNS. `rv_status` is the horizon status for every chain, so realised variance of excluded
chains can be compared (`RV_selection`); only status OK has a spread and enters the comparison. A NULL close counts as a missing price.

## Assumptions and limits
- Observed sessions are dates present in the index or futures tables. A date missing from BOTH is invisible to the calendar; prev_close breaks (warning, Q06) are the check.
- Implied variance uses the futures forward and option closes; realised variance uses the spot price index (no dividends) at daily closes only.
- Both use ACT/365 calendar maturity, so weekends and holidays are in T but contribute no separate return.
- Overlap: observations of one expiry share returns. Do not treat n as independent observations or compute naive t-statistics.
- Short horizons rest on very few returns and are very noisy; read the DTE breakdown before pooled means.
- Regimes are the project's trailing futures-volatility labels and the 2020-02-15 to 2020-06-30 period.

## Commands
    python scripts/build_realised_variance.py <run_id>
    python scripts/review_realised_variance.py <run_id>
    python scripts/run_realised_variance_sql.py <run_id>
