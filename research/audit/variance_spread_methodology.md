# Variance spread statistical validation (not validated until real outputs and SQL checks are reviewed)

**A positive ex-post variance spread does not prove a profitable trading strategy.** It ignores trading costs, execution, margin and the path of any position.

## Question and measures
Is implied variance generally above the variance realised to the same expiry? Primary: variance_spread = IV - RV. Supplementary: volatility_spread = sqrt(IV) - sqrt(RV).

## Samples
primary (current maturity, status OK), conditional (NIFTY next), experimental (BANKNIFTY next), selection_diagnostic (IV and RV computable, candidate-ineligible), excluded
(estimator failed, RV incomplete, nonpositive maturity). Every RV row is preserved in VSR02. Ticker and maturity are never pooled.

## Dependence
Daily rows share expiries and return windows, so no independent-row t-test is used.
- Moving block bootstrap on calendar months (1, 3, 6): consecutive months, empty months kept, all rows of a drawn month retained; percentile intervals.
- Supplementary: blocks of consecutive expiry cycles (3, 6, 12).
- Intervals are withheld when (units with data) / block length < 10. Yearly and regime subsets often fail this at length 3.
- Equal-expiry mean: each row weighs 1 / (rows of its expiry) in the full sample; repeated draws accumulate.
- Newey-West (Bartlett) on one row per trade date, lag = longest return horizon in the series, with the automatic rule beside it. Lags count rows, so gaps from ineligible days are ignored.
- Non-overlap: greedy by trade date (next start >= previous expiry), from the 1st, 6th and 11th observation. Block length 1 is an ordinary bootstrap of the selected rows.
  Selection uses dates only. It usually picks rows right after an expiry, so its horizon mix differs from the full sample.

## Comparisons and sensitivities
- Paired A - B on trade date, with the same block bootstrap; unmatched counts reported. Current and next cover different horizons on the same date, so a difference is not a pure maturity effect.
- Selection (VSR15): eligible against ineligible-computable, by regime and period; volume 1 / 10 / 100 with the K0 rule fixed. Failed estimates are not missing at random and have no spread.
- Rates: the rate only scales the first term, so 5% and 7% are derived exactly from the stored term1 and correction. Stored 5/7% rows exist only for the baseline K0 policy and are used as an SQL check where the strips are identical.
- Extremes are kept. Trimmed and drop-10 means in VSR08 are sensitivities only.

## Limits
Intervals are not adjusted for multiplicity. Block bootstrap assumes roughly stable dependence. Close prices, not quotes. Regimes are retrospective labels. Spot-index RV against futures-based IV.

## Commands
    python scripts/build_variance_spread_review.py <run_id>
    python scripts/review_variance_spread.py <run_id>
    python scripts/run_variance_spread_sql.py <run_id>

Outputs: research/audit/variance_spread_<run_id>/ (VSR01-VSR20, VSR_fingerprint, VSR_sql_checks).
