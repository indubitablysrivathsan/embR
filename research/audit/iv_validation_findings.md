# embR — IV Data Validation Findings

**Source:** audit report supplied by the project owner for IV run `20261220T190240Z-f2a0`.
Findings are recorded as received. The "Reconciliation notes" section at the end was added during repository review.
Reproduce the numbers with `python scripts/run_iv_validation.py` (outputs `research/audit/iv_validation_<run>/*.csv`).

**Purpose:** Context for continuing the research and validation work. This report covers audit findings only, not IV implementation instructions.

## 1. Dataset and scope

- Primary indices: NIFTY and BANKNIFTY.
- FINNIFTY and MIDCPNIFTY excluded due to weaker futures data coverage/freshness.
- Actual audit run: `20261220T190240Z-f2a0`.
- Total candidate observations: 73,798.
- Eligible observations: 70,207.
- Successfully solved: 70,191 (99.977%).
- 16 eligible observations failed theoretical lower bounds.

## 2. Expiry normalization

The research database contains these normalized views:

```sql
CREATE OR REPLACE VIEW research.opt_eod_normalised AS
SELECT
    o.*,
    COALESCE(m.normalised_expiry, o.expiry) AS normalised_expiry
FROM canon.opt_eod o
LEFT JOIN ref.expiry_date_map m
    ON m.ticker = o.ticker
   AND m.raw_expiry = o.expiry;

CREATE OR REPLACE VIEW research.fut_eod_normalised AS
SELECT
    f.*,
    COALESCE(m.normalised_expiry, f.expiry) AS normalised_expiry
FROM canon.fut_eod f
LEFT JOIN ref.expiry_date_map m
    ON m.ticker = f.ticker
   AND m.raw_expiry = f.expiry;
```

Expiry-sensitive matching uses ticker, trade date, and normalized expiry. The existing `research.opt_monthly_1m` view is already normalized.

## 3. Theoretical bounds and solver validation

Black-76 theoretical bounds were checked using the normalized futures close and discount factor.

Results:
- Primary moneyness band (0–0.5%): 100% within theoretical bounds.
- Secondary band (0.5–1.0%): 16 lower-bound violations.
- BANKNIFTY: 9 violations.
- NIFTY: 7 violations.
- All 16 violations have one day to expiry.

These observations were retained as flagged records, not clipped or repaired.

Numerical solver validation:
- 99.977% of eligible observations solved.
- Maximum absolute pricing residual approximately 1e-8.
- No observations with vega below 10 in the reported samples.
- Underlying/index mismatch flags: zero.

## 4. Futures and parity validation

Parity-implied forwards were compared against normalized futures closes.

Median absolute differences:
- BANKNIFTY: 1.48 bps.
- NIFTY: 1.31 bps.

This supports using normalized futures closes as the forward baseline. It does not prove that all individual EOD option prices are synchronous or executable.

## 5. Rate sensitivity

Compared 5%, 6%, and 7% interest-rate scenarios.

Median absolute IV differences from the 6% baseline:
- BANKNIFTY: approximately 0.0066–0.0068 volatility points.
- NIFTY: approximately 0.0054–0.0057 volatility points.

95th-percentile differences remain below 0.019 volatility points.

Conclusion: IV estimates are relatively insensitive to the provisional rate assumption.

## 6. IV distribution

Primary-band median IV:

| Index | Calls | Puts |
|---|---:|---:|
| BANKNIFTY | 16.079% | 16.214% |
| NIFTY | 13.382% | 13.440% |

The distributions are right-skewed, with means above medians.

Maximum IV:
- BANKNIFTY: 188.31%.
- NIFTY: 148.30%.

## 7. Extreme-IV validation

Observations were grouped by normalized DTE:

| Index | DTE | Observations | IV above 50% | IV above 100% |
|---|---|---:|---:|---:|
| BANKNIFTY | 0–2 | 3,207 | 48 | 14 |
| BANKNIFTY | 3–7 | 5,671 | 49 | 9 |
| BANKNIFTY | 8–14 | 9,006 | 132 | 7 |
| BANKNIFTY | 15–30 | 18,135 | 145 | 0 |
| BANKNIFTY | 30+ | 1,316 | 9 | 3 |
| NIFTY | 0–2 | 2,827 | 14 | 14 |
| NIFTY | 3–7 | 5,000 | 18 | 7 |
| NIFTY | 8–14 | 7,859 | 36 | 0 |
| NIFTY | 15–30 | 16,020 | 22 | 0 |
| NIFTY | 30+ | 1,150 | 14 | 0 |

Findings:
- Extreme values are concentrated in March 2020.
- All NIFTY observations above 100% occur at 0–2 DTE.
- BANKNIFTY extremes also occur at longer maturities.
- Some longer-dated BANKNIFTY observations have thin-volume and extreme-parity flags.
- The 0–2 DTE buckets have no thin-volume or extreme-parity flags under current thresholds.

Do not impose arbitrary IV caps, winsorization, or crisis-period exclusions. Retain raw observations and quality flags.

## 8. Temporal continuity validation

Changes were calculated using actual trading-session gaps, not calendar-day gaps.

Major clusters:

| Index | Period | Session gap | Contracts | Median IV change |
|---|---|---:|---:|---:|
| BANKNIFTY | May 2019 | 1 | 10 | -24.62 vol pts |
| NIFTY | May 2019 | 1 | 6 | -20.25 vol pts |
| BANKNIFTY | Feb 2021 | 4 | 12 | +14.25 vol pts |
| NIFTY | Jan 2025 | 1 | 10 | +11.30 vol pts |
| NIFTY | Jan 2025 | 3 | 6 | +16.17 vol pts |
| NIFTY | Mar 2020 | 2 | 6 | -11.91 vol pts |
| BANKNIFTY | Apr 2020 | 3 | 5 | -12.49 vol pts |

Interpretation:
- May 2019 shows broad IV compression across both indices and both option types.
- March–April 2020 shows repeated repricing during the COVID volatility regime.
- January 2025 shows broad NIFTY IV expansion, including a consecutive-session move.
- February 2021 and May 2025 contain additional expansion episodes.

These are fixed-contract IV changes, not constant-maturity or constant-moneyness index changes. They combine volatility repricing, moneyness movement, time decay, and possible EOD asynchrony.

Do not automatically remove large temporal changes.

## 9. Remaining data limitations

- EOD consistency does not establish executable or synchronous option/futures prices.
- Stale last-trade prices remain a concern, particularly for far-OTM options.
- Quality flags can overlap and should not be summed as mutually exclusive categories.
- Model-free IV measures must not be called India VIX or described as replicating it.
- Implied variance minus subsequently realized variance should be described as an ex-post realized variance premium.

## 10. Overall validation assessment

The major validation checks have produced encouraging results:
- Strong solver convergence.
- No primary-band theoretical-bound violations.
- Close parity-implied forward agreement with normalized futures.
- Low interest-rate sensitivity.
- Numerically negligible solver residuals.
- Extreme observations are concentrated in identifiable market regimes.
- Large temporal repricing events are broad enough to warrant retention rather than automatic filtering.

The main unresolved concerns are EOD price quality, synchronization, and reproducibility of the underlying normalized data views and expiry mapping.

The methodology remains proposed, not frozen. Further work should focus on documenting and validating these remaining data limitations rather than changing the IV observations to make the distributions look cleaner.

---

## Reconciliation notes (added in repository review)

- DTE-bucket totals in section 7 sum to 37,335 (BANKNIFTY) and 32,856 (NIFTY). The eligible counts are 37,344 and 32,863 (Query 8: 18,667 + 18,677 and 16,432 + 16,431). The gaps, 9 and 7, equal the unsolved lower-bound violations in section 3, so the buckets cover exactly the solved rows.
- The 16 violations all sit at 1 DTE. A 5% to 7% rate change moves the discounted lower bound by roughly `intrinsic * T * 0.01`, a few hundredths of an index point at 1 DTE, so the violations are not a rate artefact. They are consistent with unsynchronised or stale closes on the last session. This is a hypothesis; `bound_violations.csv` lists shortfall, volume and flags per row for inspection.
- Section 5 units are percentage points of annualised vol (0.0066 means IV moves by 0.0066 percentage points, i.e. 6.6e-5 in decimal).
