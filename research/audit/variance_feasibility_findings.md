# embR - historical strike coverage, truncation, gaps and liquidity sensitivity: findings

**Status: TEMPLATE. The real-database historical run has not been reviewed yet; nothing below Section 2 is a result.** Do not infer any result from the synthetic tests.
After `python scripts/run_variance_audit.py`, `research/audit/variance_feasibility_<run_id>/FINDINGS_DRAFT.md` contains every table below generated from the CSVs. Copy the
numbers, then write the interpretation. Coverage evidence is necessary, not sufficient for an estimator.

## 1. Questions this document must answer, and where the evidence is

| Question | Evidence (CSV) | How to read it (no fixed pass/fail cutoff; report what is observed) |
|---|---|---|
| How many cycles and chains support each statement? | `H_cycle_inventory`, `n_cycles_adequate`, `n_chains` | A cell with few adequately sampled cycles (`low sample`) is not evidence either way. |
| How many OTM strikes remain per side as the volume filter tightens (0, 1, 10, 100, 1000)? | `H_historical_strip_summary` (puts/calls medians; p10 and worst cycle) | Compare thresholds side by side; the thresholds are diagnostics, not eligibility rules. |
| How often is the strip two-sided? | `cycles_two_sided_*` | A strip with one side only cannot straddle the forward. |
| How far does the strip reach (truncation)? | `H_historical_strip_summary` moneyness columns; `H_historical_band_coverage` | Reach in % of forward and in ATM-straddle standard deviations (`G_sd_coverage`). |
| How large are gaps between adjacent strikes? | `cycles_max_gap_*`, `G_gap_distribution` | Large gaps at the wings versus the centre matter differently. |
| Is the result driven by a few cycles? | `H_historical_band_coverage` cycle min/p10/median/p90 vs `pooled_share`; `H_weakest_cycles` | A high pooled share with a zero cycle minimum is a weak-cycle problem, not a pass. |
| Does it differ by maturity and by ticker? | `H_role_comparison`, `H_ticker_comparison`, per-ticker tables | Never pool NIFTY and BANKNIFTY; compare current vs next maturity at matching DTE groups. |
| Does it depend on DTE? | DTE groups `0-5`, `6-15`, `16+` and `G_*` by `dte_bucket` | Near-expiry strips shrink; report where coverage breaks. |
| Are there data-quality confounders? | `E_*` (bounds), `F_*` (parity), `D_*` (liquidity/stale evidence), `A_selection_summary` | Coverage on paper may rest on stale or non-synchronous quotes. |

## 2. Results (to be completed from the real run)

Run id: ____  Database snapshot / date: ____  Cycles covered (NIFTY / BANKNIFTY): ____ / ____  Chains: ____  Observations: ____
Excluded observations and reasons (`A_selection_summary`): ____

### 2.1 Strike coverage and liquidity sensitivity
_(fill from FINDINGS_DRAFT sections 2 and 3)_

### 2.2 Truncation
_(section 4)_

### 2.3 Gaps
_(section 5)_

### 2.4 Weak cycles, maturity and ticker differences
_(sections 6 and 7)_

### 2.5 Bounds, parity, staleness context
_(`E_*`, `F_*`, `D_*`)_

## 3. Decision to record
Whether the historical data supports a defensible model-free variance-strip estimator, for which ticker, maturity (current / next), DTE range and period, under which strike-range and
liquidity restrictions, and what remains unproven. State explicitly that passing the coverage audit does not establish estimator validity.

## 4. Known limitations and open assumptions
- Coverage metrics are necessary conditions only; discretisation error, truncation error and quote quality are separate questions that need the estimator itself (not built).
- Cycle cells and DTE groups are coarse (`0-5`, `6-15`, `16+`); finer breakdowns exist in the pooled `G_*` blocks.
- The ATM-straddle standard-deviation scale is a yardstick, not an implied volatility.
- Scheduled sessions (after the last observed date) rest on the declared NSE holiday list and the Muhurat assumption; expiries beyond `va_schedule_known_through` are excluded and reported.
- `monthly_expiry_windows` defines cycles; a missing or mis-ordered expiry there changes the pairs. `A_cycle_validation` checks successor consistency.
- Volume units are those of the source field; the five thresholds are sensitivity diagnostics only.
- Observations before the data window in which contracts were listed but untraded may be absent from the source; absence is not distinguishable from non-listing.
