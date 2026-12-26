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

## 5. Tests (see also section 8)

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

## 7. Estimator-policy sensitivity experiments (K0 vs wing liquidity, gaps, comparability, verification)

**Status: experiments only. No policy is selected or frozen. Real-database results must be reviewed first.** The baseline policy, the futures forward, ACT/365 calendar T, the 6% rate with 5%/7% sensitivity and all existing outputs are unchanged.

### 7.1 Policies

| Policy | K0 | K0 premium | Wings |
|---|---|---|---|
| `baseline` (existing) | highest listed strike <= futures forward | legs must pass the volume threshold; one qualifying leg allowed and flagged | threshold |
| `k0_two_leg` | same | **both** legs need a valid positive close; no volume filter at K0 (`no_two_leg_premium_at_k0` otherwise) | threshold |
| `k0_any_leg` | same | any positive-close leg(s), no volume filter; a single leg is flagged `k0_single_leg` | threshold |

Single-leg K0 is therefore tested separately (`k0_any_leg` vs `k0_two_leg`, and `VPX_single_leg_k0`), never silently mixed in. At threshold 0 the K0 legs are already unfiltered, so `k0_any_leg` equals `baseline` there (a hard validation check). The extra policies run at the base rate;
they live in `res.vp_policy_results`, and `res.vp_policy_all` (view) unions them with the baseline base-rate rows. Warning `k0_leg_below_volume_threshold` marks chains whose K0 premium uses a leg below the wing threshold.

### 7.2 Outputs added (`research/audit/variance_pilot_<run_id>/`)

| File | Content |
|---|---|
| `VPX_policy_overview`, `VPX_policy_paired` | Policy a vs b: eligible, ok under each, **common sample**, **gained**, **lost**, paired iv (vol pts) and variance-ratio differences on the common sample (pooled and by DTE group). |
| `VPX_policy_status`, `VPX_policy_failures`, `VPX_policy_warnings`, `VPX_policy_transitions` | Success, failure reasons, warnings per policy; baseline outcome -> policy outcome matrix. |
| `VPX_single_leg_k0` | Chains that succeed only with one K0 leg, and their paired difference vs baseline. |
| `VPX_threshold_paired` | Threshold a -> b per policy with full comparability. (`VP_liquidity_sensitivity`, `VP_rate_sensitivity`, `VP_forward_diagnostic` also now carry eligible / ok-under-each / common / gained / lost.) |
| `VPX_zero_volume_effect` | Zero-volume strikes in the strip and the share of the strip sum they carry at threshold 0; paired effect of removing them (threshold 1 minus 0). |
| `VPX_gap_summary`, `VPX_gap_effect`, `VPX_gap_examples`, `VP_gap_examples_strikes.csv` | Largest gap in strike units, % of forward and multiples of the **normal listed strike interval** (modal gap between listed strikes within +/-10% of F); share of the strip sum carried by interval width beyond the normal grid; paired threshold differences bucketed by gap multiple (reporting buckets, **not cut-offs**); chain examples with strike rows. |
| `VP_verification.csv`, `VP_verification_summary.csv` | Independent reconstruction (below). |
| `VP_run_fingerprint.csv` | Row counts, successes, rounded variance sums and an md5 of the ordered results per table, policy, rate and threshold (determinism). |

Gap quantification is **diagnostic only**: no gap cut-off and no interpolation exist. `gap_excess_share_of_strip` = (S - S_capped)/S where S_capped re-weights each interval at min(dK, normal interval): it measures how much of the strip sum rests on gap-widened intervals; it is not a corrected estimate.

### 7.3 Independent numerical verification (hard check on every run)

`variance_pilot_verify.py` is a second implementation (plain Python; it does not import the estimator) that rebuilds the strip from the **raw rows in `res.va_obs`** for a deterministic stride sample of chains
(`vp_verify_sample`, plus the detail and gap-example chains; includes failures), every threshold and policy at the base rate, and compares K0, ATM premium, OTM side counts, strip sum, forward correction, annualised variance, implied volatility, status/failure reason; for the detail chains also every strike row (included strikes and
sides, premium, endpoint and interior dK, contribution). Any mismatch fails the run.

### 7.4 Determinism between runs

    python scripts/compare_pilot_runs.py <run_id_a> <run_id_b> --out comparison.csv

Compares every common file (floats with relative tolerance 1e-12, run ids ignored) and reports identical / numerically_equal / different / present in one run only. For runs made after this change, `VP_run_fingerprint.csv` also compares the chain-level results themselves (md5 of the ordered rows).

### 7.5 How the real results should be read (hypotheses to test, not conclusions)

1. Zero-volume far-OTM closes inflate variance (volume 0 -> 1 lowers BANKNIFTY next-maturity iv by ~7.5 points): check `VPX_zero_volume_effect` (strip share carried by zero-volume strikes) and whether the effect concentrates where the minimum tick premium sits on many far strikes.
2. Failures at stricter thresholds come from K0, not the wings: compare `no_premium_at_k0` counts (baseline) with `VPX_policy_transitions` and the wing failures that remain under `k0_two_leg`.
3. If `k0_two_leg` gains chains without shifting the common sample, K0 liquidity is not driving the estimate; if it shifts the common sample, K0 matters and the gained chains deserve scrutiny (`k0_leg_below_volume_threshold`).
4. Large gaps remain: `VPX_gap_effect` shows whether estimates differ between thresholds more in gappy strips. Conditional stability on a stricter filter is not evidence that the filter is better when the sample changes: always read common sample, gained and lost together.

A K0 / wing liquidity recommendation will be written only after these outputs from the real run have been reviewed, and any adopted policy would receive a new version and config, not an edit of this pilot.

## 8. Tests (145 in the suite, including the policy, review, determinism and eligibility tests)

Added: policy unit tests (two-leg requirement, single leg, invalid policy); `test_variance_policies.py` (hand-computed K0 cases A-E: thin put, both legs thin, invalid put, a gap, zero-volume wings; paired gained/lost/common counts; comparability invariants on every comparison block; gap units, multiples and the strip-sum decomposition; the modal-not-minimum normal interval; verification catching tampering; the verifier not importing the estimator; run comparison ignoring run ids and detecting drift; policy invariants in the hard validation).
Mutating the two-leg rule, the K0 exemption, the K0 override, and the normal-interval rule each fails tests.

## 9. Read-only review of an existing run

    python scripts/review_pilot_policy.py <latest_run_id>

Re-estimates nothing and opens the database read-only. It refuses to run unless `VP_run_fingerprint.csv` of that run matches the current `res.vp_*` tables. Output: `research/audit/variance_pilot_<run_id>_review/`.

| File | Question |
|---|---|
| `VPR_k0_common_change` | How much do common chains change under `k0_two_leg`, split by whether the baseline used one K0 leg or both (both = identical by construction)? |
| `VPR_recovered_quality` | Are recovered chains like common chains in level, strike count, wing reach, gaps and contribution shares, within DTE group? |
| `VPR_recovered_continuity` | Are day-to-day changes into and between recovered chains larger than between common chains? |
| `VPR_threshold_common`, `VPR_threshold_tails` | Thresholds 1, 10, 100 under `k0_two_leg` on one three-way common sample. |
| `VPR_verification_coverage` | Independent reconstructions by policy, threshold and outcome. Strike-by-strike comparison covers the detail chains only; the parity forward and gap metrics are not independently rebuilt. |


## 10. Determinism: tied rows and failure precedence

`VPX_policy_transitions` differed between two real runs because it was sorted only down to `n_chains`; rows with equal counts came out in either order. The comparison script aligns rows by **position**, deliberately, so output order must be fully specified. `VPX_policy_transitions`, `VPX_policy_failures`, `VPX_gap_examples`, `VP_ticker_comparison` and `VP_failure_examples` now sort on complete keys. Estimates and failure reasons are unchanged.

When several failure conditions hold, the first in `variance_strip.FAILURE_PRECEDENCE` is reported. Reasons are never merged.

`VP_input_fingerprint.csv` (new) hashes `res.va_obs` and `res.va_calendar`. Runs made before it cannot be compared on inputs.

**Status: open** until two real-database runs compare identical.

## 11. Eligibility sensitivity review (read-only; nothing adopted)

    python scripts/review_pilot_eligibility.py <latest_run_id>

`k0_two_leg` at thresholds 1 and 10, with 100 for comparison. Levels are in `config/variance_eligibility.yaml`. Raw results are not changed. Output: `research/audit/variance_pilot_<run_id>_eligibility/`.

| File | Content |
|---|---|
| `VPE_summary` | All successful chains and each filter: retention, iv quantiles, iv of rejected chains, split into baseline_ok and recovered. |
| `VPE_cycle_coverage`, `VPE_continuity` | Cycles kept or lost; consecutive-session iv changes where both days pass. |
| `VPE_rejections` | Which criterion of each combined set rejects chains, alone or with others. |
| `VPE_chain_metrics` | One row per successful chain and threshold with every filter quantity. |
| `VPE_example_chains`, `VPE_example_strikes` | Extreme, sparse and typical recovered chains, strike by strike. |
| `VPE_reconstruction` | Independent rebuild of **every** `k0_two_leg` chain at these thresholds, failures included. |

Reading notes:
- At thresholds of 1 or more, a zero-volume wing is excluded, so `stale_contribution` can only come from K0 legs. `unchanged_contribution` (unchanged close at any volume) is a broader proxy and does not prove a price is stale.
- Gap excess is a share of the strip sum. `gap_excess_share_of_variance` rescales it by term1 / variance.
- Continuity after filtering is a conditional sample: read it with the number of pairs retained. A smoother series is not evidence that a filter is right.

## 12. Stress-period retention and source of gap excess (read-only)

    python scripts/review_pilot_stress.py <latest_run_id>

`VPS_retention_by_regime` reports successes relative to all eligible chains (T > 0) and filter passes relative to both, by trailing futures-volatility regime (top 10% = stress, next 20% = elevated; ranked in-sample) and for 2020-02-15 to 2020-06-30. `VPS_gap_source` splits gap excess into a **listing** part (the listed grid is wider than the normal interval) and an **exclusion** part (listed strikes not used). "Listed" means present in the EOD data. The `max_excluded_gap_share` levels are sensitivity parameters.

## 13. Economic validation (read-only)

    python scripts/review_pilot_validation.py <latest_run_id>

`VPV_matched_1_vs_10`: thresholds 1 and 10 on identical chains. `VPV_gap_experiment`: interior strikes deleted from well-populated threshold-1 chains using sparser chains' patterns (wing ends kept); measures omitted strikes, not bad quotes. `VPV_vix_summary`, `VPV_vix_daily`: NIFTY only, the expiry closest to 30 calendar days (23 to 37), no interpolation; not a replication. Tolerances for "acceptable" should be written down before these outputs are read.

## 14. Eligibility and tail-policy experiment v2 (read-only; nothing adopted)

    python scripts/review_pilot_eligibility_v2.py <latest_run_id>

Scenarios: `config/variance_eligibility_v2.yaml`. One factor at a time on the `k0_two_leg` strip at wing thresholds 1 and 10 (100: reference only). Output: `research/audit/variance_pilot_<run_id>_eligibility_v2/VPE2_*`, plus `VPE2_chain_flags` (every chain and policy with its reason) and `VPE2_fingerprint`.

- K0 rules and minimum counts decide eligibility only. Values on common chains are identical by construction, so compare what is **excluded**.
- Moneyness caps re-estimate the same formula on fewer strikes; K0 is always kept.
- `parity_gap_pct` = |C - P - e^{-rT}(F - K0)| / F is a diagnostic, not a policy. In the 2020-04-15 BANKNIFTY case the put value used in the test is derived from the reported K0 mean.
- `k0_at_least_one_traded` does not remove that case if the put traded.
- `n_high_vol`: top decile of the threshold-1 reference iv within ticker and role. It is defined from the estimator itself, so read it beside the futures-volatility regimes.
- Denominator `n_source`: chains with T > 0.
