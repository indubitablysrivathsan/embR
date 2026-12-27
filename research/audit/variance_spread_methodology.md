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
- Supplementary: blocks of consecutive expiry cycles (3, 6, 12); cycles come from `monthly_expiry_windows` (VSR00), so a cycle with no
  observation or no eligible row stays an empty unit (within the series' first to last eligible expiry).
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

## Finalisation (v1)

    python scripts/finalise_variance_spread.py <run_id>     # after build, review and run_variance_spread_sql

Settings: `config/variance_spread_final.yaml`. Output: `variance_spread_<run_id>/publication/`.

### Proposed inference (frozen only once the real-data audit passes)
- Estimand: observation-weighted mean of IV - RV (annualised variance, ACT/365).
- Primary interval: 3-calendar-month moving block bootstrap, percentile 95%. A design choice, not statistically optimal. Months run from first to last trade month, empty months included;
  no rows are created. The bootstrap is not circular, so months at the two ends are drawn less often.
- Order of reading: NIFTY current, BANKNIFTY current, NIFTY next, BANKNIFTY next; never pooled. Regimes and subgroups are exploratory.
- No p-values are implemented, so none are reported and no Holm adjustment is made. Intervals are unadjusted.
- HAC: rows ordered by trade date; lag counted in ROWS (the longest horizon in trading-session returns, not calendar days); Bartlett weights; no small-sample correction; normal 1.96.
  Indexing by row compresses gaps. k rows always span at least k sessions, so a lag equal to the longest horizon still includes every pair of
  overlapping windows, but the Bartlett weight at row lag k is not the weight for k sessions (nor for calendar days). Missing dates are not filled.
  A Bartlett lag equal to the horizon down-weights the longest overlaps heavily, so HAC may understate uncertainty.
- Effective blocks = months (or cycles) holding data / block length; below 10 the estimate is shown without an interval. It is a guard, not an
  effective sample size.
- Independent check: `python scripts/check_bootstrap_reference.py <run_id>`. The SQL checks cover point estimates only, not intervals.

### Non-overlap
The greedy rule takes the next row whose trade date is at or after the previous expiry. It never overlaps, but after the first pick different start offsets select the same rows,
so offsets are diagnostics, not separate robustness samples. Fixed-DTE (tolerance 3 days, tie: larger DTE) and earliest/mid/latest selections take one row per expiry, then drop
any that overlap an earlier one. No interval is attached to these; they are descriptive. VSR12 does carry intervals for greedy selections: diagnostic only. Lag-1 autocorrelation is reported.

### Regimes
`full_sample_threshold_trailing_vol` (earlier "stress/elevated/normal") uses backward-looking volatility but whole-sample cut-offs, so it is NOT ex-ante. The ex-ante label
compares volatility with cut-offs from strictly earlier values (at least 252 of them). RV terciles are ex-post outcomes. COVID disruption is 2020-02-15 to 2020-06-30 inclusive.

### Missing sessions
The calendar is inferred from index and futures data; a session missing from both cannot be detected, and no authoritative historical exchange calendar is stored in the
repository. Complete coverage is therefore not claimed. See `missing_session_audit.csv`.

### Selection
The waterfall assigns each positive-maturity chain to the first stage it fails. Excluded chains are not missing at random, above all BANKNIFTY next.
