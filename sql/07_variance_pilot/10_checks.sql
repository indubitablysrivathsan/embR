-- Variance estimator PILOT outputs over res.vp_chain_results (one row per ticker x trade_date x normalised expiry x volume threshold x rate scenario).
-- Units: iv columns are annualised volatility in decimals (0.16 = 16%); *_vol_pts are percentage points. Observations and conclusions are kept apart:
-- these blocks report what the estimator produced; nothing here filters, repairs or interpolates. rate_scenario 'base' = vp_rate_base.

-- name: VP_validation
-- description: hard integrity checks on the result table. A failure aborts the run after the CSVs are written.
WITH r AS (SELECT * FROM res.vp_chain_results),
chk AS (
    SELECT 'unique_result_keys' AS check_name, count(*) AS n_checked, count(*) - count(DISTINCT (ticker, trade_date, normalised_expiry, volume_threshold, rate)) AS n_violations,
           '(ticker, trade_date, normalised_expiry, volume_threshold, rate)' AS detail FROM r
    UNION ALL SELECT 'every_chain_present_in_every_scenario', (SELECT count(*) FROM res.va_chain) * (SELECT count(DISTINCT (volume_threshold, rate)) FROM r),
           abs((SELECT count(*) FROM res.va_chain) * (SELECT count(DISTINCT (volume_threshold, rate)) FROM r) - (SELECT count(*) FROM r)), 'nothing is dropped silently'
    UNION ALL SELECT 'status_is_ok_or_failed', count(*), count(*) FILTER (WHERE status NOT IN ('ok', 'failed')), '' FROM r
    UNION ALL SELECT 'ok_results_have_positive_finite_variance', count(*) FILTER (WHERE status = 'ok'),
           count(*) FILTER (WHERE status = 'ok' AND (variance IS NULL OR isnan(variance) OR variance <= 0 OR iv IS NULL)), '' FROM r
    UNION ALL SELECT 'failed_results_have_class_and_reason', count(*) FILTER (WHERE status = 'failed'),
           count(*) FILTER (WHERE status = 'failed' AND (failure_class IS NULL OR failure_reason IS NULL)), '' FROM r
    UNION ALL SELECT 'ok_results_have_positive_maturity_and_enough_strikes', count(*) FILTER (WHERE status = 'ok'),
           count(*) FILTER (WHERE status = 'ok' AND (maturity_years <= 0 OR n_strikes < $vp_min_strikes_total OR n_put_strikes < 1 OR n_call_strikes < 1)), '' FROM r
    UNION ALL SELECT 'maturity_equals_calendar_days_over_basis', count(*) FILTER (WHERE dte_calendar_days IS NOT NULL),
           count(*) FILTER (WHERE dte_calendar_days IS NOT NULL AND abs(maturity_years * $vp_day_count_basis - dte_calendar_days) > 1e-9), 'T = calendar days / basis; independent of trading-session DTE' FROM r
    UNION ALL SELECT 'expiry_day_observations_fail_as_nonpositive_maturity', count(*) FILTER (WHERE dte_calendar_days = 0),
           count(*) FILTER (WHERE dte_calendar_days = 0 AND NOT (status = 'failed' AND failure_reason = 'nonpositive_maturity')), 'T = 0' FROM r
    UNION ALL SELECT 'no_negative_calendar_dte', count(*), count(*) FILTER (WHERE dte_calendar_days < 0), '' FROM r
    UNION ALL SELECT 'strike_count_nonincreasing_with_volume_threshold', count(*),
           count(*) FILTER (WHERE b.n_strikes > a.n_strikes), 'qualifying sets are nested, so a stricter threshold cannot add strikes'
    FROM res.vp_chain_results a JOIN res.vp_chain_results b ON a.ticker = b.ticker AND a.trade_date = b.trade_date AND a.normalised_expiry = b.normalised_expiry
         AND a.rate = b.rate AND a.volume_threshold < b.volume_threshold
    UNION ALL SELECT 'ok_at_stricter_threshold_implies_structure_at_looser', count(*),
           count(*) FILTER (WHERE b.status = 'ok' AND a.failure_class IN ('insufficient_data')), ''
    FROM res.vp_chain_results a JOIN res.vp_chain_results b ON a.ticker = b.ticker AND a.trade_date = b.trade_date AND a.normalised_expiry = b.normalised_expiry
         AND a.rate = b.rate AND a.volume_threshold < b.volume_threshold
    UNION ALL SELECT 'policy_results_complete', (SELECT count(*) FROM res.va_chain) * (SELECT count(DISTINCT volume_threshold) FROM r) * (SELECT count(DISTINCT k0_policy) FROM res.vp_policy_results),
           abs((SELECT count(*) FROM res.va_chain) * (SELECT count(DISTINCT volume_threshold) FROM r) * (SELECT count(DISTINCT k0_policy) FROM res.vp_policy_results) - (SELECT count(*) FROM res.vp_policy_results)),
           'every chain x threshold x extra policy at the base rate'
    UNION ALL SELECT 'policy_unique_keys', count(*), count(*) - count(DISTINCT (ticker, trade_date, normalised_expiry, volume_threshold, k0_policy)), '' FROM res.vp_policy_results
    UNION ALL SELECT 'k0_any_leg_equals_baseline_at_threshold_zero', count(*),
           count(*) FILTER (WHERE b.status <> p.status OR coalesce(b.variance, -1) <> coalesce(p.variance, -1)), 'at threshold 0 K0 legs are already unfiltered'
    FROM res.vp_policy_results p JOIN res.vp_chain_results b ON b.ticker = p.ticker AND b.trade_date = p.trade_date AND b.normalised_expiry = p.normalised_expiry
         AND b.volume_threshold = p.volume_threshold AND b.rate_scenario = 'base' WHERE p.k0_policy = 'k0_any_leg' AND p.volume_threshold = 0
    UNION ALL SELECT 'policies_identical_when_both_k0_legs_pass_the_baseline_filter', count(*),
           count(*) FILTER (WHERE p.status <> b.status OR coalesce(p.variance, -1) <> coalesce(b.variance, -1)), 'K0 premium is the same, so the estimate must be identical'
    FROM res.vp_policy_results p JOIN res.vp_chain_results b ON b.ticker = p.ticker AND b.trade_date = p.trade_date AND b.normalised_expiry = p.normalised_expiry
         AND b.volume_threshold = p.volume_threshold AND b.rate_scenario = 'base' WHERE b.status = 'ok' AND NOT b.k0_single_leg
    UNION ALL SELECT 'any_leg_structurally_covers_baseline', count(*) FILTER (WHERE b.status = 'ok'),
           count(*) FILTER (WHERE b.status = 'ok' AND p.failure_class = 'insufficient_data'), 'a usable K0 under the filter is also usable without it'
    FROM res.vp_policy_results p JOIN res.vp_chain_results b ON b.ticker = p.ticker AND b.trade_date = p.trade_date AND b.normalised_expiry = p.normalised_expiry
         AND b.volume_threshold = p.volume_threshold AND b.rate_scenario = 'base' WHERE p.k0_policy = 'k0_any_leg'
    UNION ALL SELECT 'two_leg_success_equals_any_leg', count(*) FILTER (WHERE t.status = 'ok'),
           count(*) FILTER (WHERE t.status = 'ok' AND (y.status <> 'ok' OR y.variance <> t.variance)), 'two usable K0 legs: both policies use the same premium'
    FROM res.vp_policy_results t JOIN res.vp_policy_results y ON y.ticker = t.ticker AND y.trade_date = t.trade_date AND y.normalised_expiry = t.normalised_expiry
         AND y.volume_threshold = t.volume_threshold AND y.k0_policy = 'k0_any_leg' WHERE t.k0_policy = 'k0_two_leg'
)
SELECT check_name, n_checked, n_violations, n_violations = 0 AS passed, detail FROM chk ORDER BY check_name;

-- name: VP_status_summary
-- description: calculation status by ticker, maturity role, volume threshold and rate scenario. Failures are classified (invalid_input / insufficient_data / mathematical); warnings are quality diagnostics on results that exist.
SELECT ticker, maturity_role, volume_threshold, rate_scenario, count(*) AS n_chains, count(*) FILTER (WHERE status = 'ok') AS n_ok,
       round(count(*) FILTER (WHERE status = 'ok') * 1.0 / count(*), 6) AS ok_share, count(*) FILTER (WHERE status = 'failed') AS n_failed,
       count(*) FILTER (WHERE failure_class = 'invalid_input') AS n_invalid_input, count(*) FILTER (WHERE failure_class = 'insufficient_data') AS n_insufficient_data,
       count(*) FILTER (WHERE failure_class = 'mathematical') AS n_mathematical,
       count(*) FILTER (WHERE status = 'ok' AND warning_count > 0) AS n_ok_with_warnings,
       count(*) < $vp_min_chains_group AS low_sample
FROM res.vp_chain_results GROUP BY ALL ORDER BY ticker, maturity_role, volume_threshold, rate_scenario;

-- name: VP_failure_summary
-- description: failure reasons at the base rate.
SELECT r.ticker, r.maturity_role, r.volume_threshold, r.failure_class, r.failure_reason, count(*) AS n_chains,
       round(count(*) * 1.0 / any_value(t.n), 6) AS share_of_group_chains
FROM res.vp_chain_results r
JOIN (SELECT ticker, maturity_role, volume_threshold, count(*) AS n FROM res.vp_chain_results WHERE rate_scenario = 'base' GROUP BY ALL) t
  ON t.ticker = r.ticker AND t.maturity_role = r.maturity_role AND t.volume_threshold = r.volume_threshold
WHERE r.rate_scenario = 'base' AND r.status = 'failed' GROUP BY r.ticker, r.maturity_role, r.volume_threshold, r.failure_class, r.failure_reason
ORDER BY r.ticker, r.maturity_role, r.volume_threshold, n_chains DESC, r.failure_reason;

-- name: VP_failure_examples
-- description: the most recent chain for each failure reason and ticker (base rate), so every failure type can be inspected in the source data.
SELECT ticker, maturity_role, trade_date, normalised_expiry, volume_threshold, failure_class, failure_reason, forward, k0, n_listed_strikes, n_strikes, n_put_strikes, n_call_strikes,
       maturity_years, variance_raw
FROM res.vp_chain_results WHERE rate_scenario = 'base' AND status = 'failed'
QUALIFY row_number() OVER (PARTITION BY ticker, failure_reason ORDER BY trade_date DESC, volume_threshold DESC, maturity_role, normalised_expiry) = 1
ORDER BY ticker, failure_reason;

-- name: VP_warning_summary
-- description: quality warnings (not filters) at the base rate. share = warned chains / chains with that status in the group.
WITH w AS (
    SELECT ticker, maturity_role, volume_threshold, status, unnest(string_split(warnings, '|')) AS warning
    FROM res.vp_chain_results WHERE rate_scenario = 'base' AND warnings <> ''
),
g AS (SELECT ticker, maturity_role, volume_threshold, status, count(*) AS n_group FROM res.vp_chain_results WHERE rate_scenario = 'base' GROUP BY ALL)
SELECT w.ticker, w.maturity_role, w.volume_threshold, w.status, w.warning, count(*) AS n_chains, any_value(g.n_group) AS n_group,
       round(count(*) * 1.0 / any_value(g.n_group), 6) AS share
FROM w JOIN g USING (ticker, maturity_role, volume_threshold, status) GROUP BY ALL ORDER BY ALL;

-- name: VP_variance_distribution
-- description: distribution of successful per-expiry implied volatility (annualised, decimals) by ticker, maturity role, DTE group and volume threshold (base rate).
SELECT ticker, maturity_role, dte_group, volume_threshold, count(*) AS n_ok, count(*) < $vp_min_chains_group AS low_sample,
       quantile_cont(iv, 0.05) AS iv_p05, quantile_cont(iv, 0.25) AS iv_p25, median(iv) AS iv_median, quantile_cont(iv, 0.75) AS iv_p75,
       quantile_cont(iv, 0.95) AS iv_p95, max(iv) AS iv_max, avg(iv) AS iv_mean, median(variance) AS variance_median
FROM res.vp_chain_results WHERE rate_scenario = 'base' AND status = 'ok' GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, volume_threshold;

-- name: VP_liquidity_sensitivity
-- description: how the estimate moves between volume thresholds (b stricter than a). Comparability: n_eligible = all chains in the group, n_ok_a / n_ok_b = successes under each threshold, n_ok_both = the common sample on which the paired differences iv_b - iv_a (vol points) are computed, n_ok_a_failed_b = chains lost, n_gained_at_b = chains gained. No threshold is preferred.
WITH a AS (SELECT * FROM res.vp_chain_results WHERE rate_scenario = 'base'),
j AS (
    SELECT x.ticker, x.maturity_role, x.dte_group, x.volume_threshold AS thr_a, y.volume_threshold AS thr_b,
           x.status AS status_a, y.status AS status_b, x.iv AS iv_a, y.iv AS iv_b, x.variance AS var_a, y.variance AS var_b
    FROM a x JOIN a y ON x.ticker = y.ticker AND x.trade_date = y.trade_date AND x.normalised_expiry = y.normalised_expiry AND x.volume_threshold < y.volume_threshold
)
SELECT ticker, maturity_role, dte_group, thr_a, thr_b, count(*) AS n_eligible, count(*) FILTER (WHERE status_a = 'ok') AS n_ok_a, count(*) FILTER (WHERE status_b = 'ok') AS n_ok_b,
       count(*) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS n_ok_both, count(*) FILTER (WHERE status_a = 'ok' AND status_b = 'failed') AS n_ok_a_failed_b,
       count(*) FILTER (WHERE status_a = 'failed' AND status_b = 'ok') AS n_gained_at_b,
       count(*) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') < $vp_min_chains_group AS low_sample,
       100 * median(iv_b - iv_a) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_diff_vol_pts,
       100 * quantile_cont(iv_b - iv_a, 0.05) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p05_diff_vol_pts,
       100 * quantile_cont(iv_b - iv_a, 0.95) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p95_diff_vol_pts,
       100 * median(abs(iv_b - iv_a)) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_abs_diff_vol_pts,
       100 * quantile_cont(abs(iv_b - iv_a), 0.99) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p99_abs_diff_vol_pts,
       100 * max(abs(iv_b - iv_a)) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS max_abs_diff_vol_pts,
       median(var_b / var_a) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_variance_ratio_b_over_a
FROM j GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, thr_a, thr_b;

-- name: VP_rate_sensitivity
-- description: rate scenario versus base. Comparability: n_eligible chains, successes under each rate, common sample (n_ok_both) on which |iv - iv_base| (vol points) is computed, chains gained and lost.
SELECT s.ticker, s.maturity_role, s.volume_threshold, s.rate_scenario, count(*) AS n_eligible, count(*) FILTER (WHERE b.status = 'ok') AS n_ok_base,
       count(*) FILTER (WHERE s.status = 'ok') AS n_ok_scenario, count(*) FILTER (WHERE b.status = 'ok' AND s.status = 'ok') AS n_ok_both,
       count(*) FILTER (WHERE b.status <> 'ok' AND s.status = 'ok') AS n_gained, count(*) FILTER (WHERE b.status = 'ok' AND s.status <> 'ok') AS n_lost,
       count(*) FILTER (WHERE b.status = 'ok' AND s.status = 'ok') < $vp_min_chains_group AS low_sample,
       100 * median(abs(s.iv - b.iv)) FILTER (WHERE b.status = 'ok' AND s.status = 'ok') AS median_abs_diff_vol_pts,
       100 * quantile_cont(abs(s.iv - b.iv), 0.95) FILTER (WHERE b.status = 'ok' AND s.status = 'ok') AS p95_abs_diff_vol_pts,
       100 * max(abs(s.iv - b.iv)) FILTER (WHERE b.status = 'ok' AND s.status = 'ok') AS max_abs_diff_vol_pts,
       100 * median(s.iv - b.iv) FILTER (WHERE b.status = 'ok' AND s.status = 'ok') AS median_signed_diff_vol_pts
FROM res.vp_chain_results s JOIN res.vp_chain_results b ON s.ticker = b.ticker AND s.trade_date = b.trade_date AND s.normalised_expiry = b.normalised_expiry
     AND s.volume_threshold = b.volume_threshold AND b.rate_scenario = 'base'
WHERE s.rate_scenario <> 'base' GROUP BY ALL ORDER BY ticker, maturity_role, volume_threshold, rate_scenario;

-- name: VP_forward_diagnostic
-- description: futures forward (baseline, unchanged) versus the parity-implied forward K* + e^{rT}(C-P), and the iv difference if the parity forward were used (diagnostic only). Comparability: n_eligible, successes with each forward, common sample n_ok_with_parity_variance, chains gained/lost by the parity forward.
SELECT ticker, maturity_role, volume_threshold, count(*) AS n_eligible, count(*) FILTER (WHERE status = 'ok') AS n_ok_futures_forward,
       count(*) FILTER (WHERE iv_parity_forward IS NOT NULL) AS n_ok_parity_forward, count(*) FILTER (WHERE status <> 'ok' AND iv_parity_forward IS NOT NULL) AS n_gained_by_parity,
       count(*) FILTER (WHERE status = 'ok' AND iv_parity_forward IS NULL) AS n_lost_by_parity, count(*) FILTER (WHERE forward_parity IS NOT NULL) AS n_with_parity_forward,
       count(*) FILTER (WHERE forward_parity IS NOT NULL) < $vp_min_chains_group AS low_sample,
       median(forward_parity_diff_bps) AS signed_median_diff_bps, median(abs(forward_parity_diff_bps)) AS abs_median_diff_bps,
       quantile_cont(abs(forward_parity_diff_bps), 0.95) AS abs_p95_diff_bps, max(abs(forward_parity_diff_bps)) AS abs_max_diff_bps,
       count(*) FILTER (WHERE warnings LIKE '%forward_differs_from_parity%') AS n_warned,
       count(*) FILTER (WHERE status = 'ok' AND iv_parity_forward IS NOT NULL) AS n_ok_with_parity_variance,   -- common sample for the iv differences below,
       100 * median(iv_parity_forward - iv) FILTER (WHERE status = 'ok' AND iv_parity_forward IS NOT NULL) AS median_iv_diff_vol_pts,
       100 * quantile_cont(abs(iv_parity_forward - iv), 0.95) FILTER (WHERE status = 'ok' AND iv_parity_forward IS NOT NULL) AS p95_abs_iv_diff_vol_pts
FROM res.vp_chain_results WHERE rate_scenario = 'base' GROUP BY ALL ORDER BY ticker, maturity_role, volume_threshold;

-- name: VP_truncation_sensitivity
-- description: how much of the strip sum comes from strikes far from the forward (a measure of how much the estimate depends on the wings), plus wing reach. Fixed bands: 5% and 10% (config vp_contribution_bands).
SELECT ticker, maturity_role, dte_group, volume_threshold, count(*) AS n_ok, count(*) < $vp_min_chains_group AS low_sample,
       median(share_beyond_5pct) AS share_beyond_5pct_median, quantile_cont(share_beyond_5pct, 0.95) AS share_beyond_5pct_p95,
       median(share_beyond_10pct) AS share_beyond_10pct_median, quantile_cont(share_beyond_10pct, 0.95) AS share_beyond_10pct_p95,
       median(put_lowest_moneyness) AS put_lowest_moneyness_median, median(call_highest_moneyness) AS call_highest_moneyness_median
FROM res.vp_chain_results WHERE rate_scenario = 'base' AND status = 'ok' GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, volume_threshold;

-- name: VP_contribution_summary
-- description: split of the strip sum between the put side, the K0 strike and the call side (medians of per-chain shares).
SELECT ticker, maturity_role, volume_threshold, count(*) AS n_ok, count(*) < $vp_min_chains_group AS low_sample,
       median(contrib_put_side / strip_sum) AS put_side_share_median, median(contrib_k0 / strip_sum) AS k0_share_median, median(contrib_call_side / strip_sum) AS call_side_share_median,
       median(forward_correction / term1) AS forward_correction_to_term1_median, max(forward_correction / term1) AS forward_correction_to_term1_max
FROM res.vp_chain_results WHERE rate_scenario = 'base' AND status = 'ok' GROUP BY ALL ORDER BY ticker, maturity_role, volume_threshold;

-- name: VP_gap_wing_diagnostics
SELECT ticker, maturity_role, dte_group, volume_threshold, count(*) AS n_ok, count(*) < $vp_min_chains_group AS low_sample,
       median(n_strikes) AS strikes_median, quantile_cont(n_strikes, 0.05) AS strikes_p05, median(max_gap_pct) AS max_gap_median, quantile_cont(max_gap_pct, 0.95) AS max_gap_p95,
       count(*) FILTER (WHERE warnings LIKE '%large_strike_gap%') AS n_large_gap, count(*) FILTER (WHERE warnings LIKE '%narrow_wing%') AS n_narrow_wing,
       count(*) FILTER (WHERE warnings LIKE '%asymmetric_wings%') AS n_asymmetric, count(*) FILTER (WHERE warnings LIKE '%stale_like_prices%') AS n_stale_like,
       count(*) FILTER (WHERE warnings LIKE '%few_strikes%') AS n_few_strikes, count(*) FILTER (WHERE k0_single_leg) AS n_k0_single_leg
FROM res.vp_chain_results WHERE rate_scenario = 'base' AND status = 'ok' GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, volume_threshold;

-- name: VP_cycle_summary
-- description: validity and level per monthly cycle (cycle-level results kept; low_sample = fewer than vp_min_chains_cycle chains).
SELECT ticker, cycle_current_expiry, maturity_role, volume_threshold, count(*) AS n_chains, count(*) < $vp_min_chains_cycle AS low_sample,
       count(*) FILTER (WHERE status = 'ok') AS n_ok, round(count(*) FILTER (WHERE status = 'ok') * 1.0 / count(*), 6) AS ok_share,
       median(iv) FILTER (WHERE status = 'ok') AS iv_median, median(n_strikes) FILTER (WHERE status = 'ok') AS strikes_median
FROM res.vp_chain_results WHERE rate_scenario = 'base' GROUP BY ALL ORDER BY ticker, cycle_current_expiry, maturity_role, volume_threshold;

-- name: VP_yearly_validity
SELECT ticker, year(trade_date) AS year, maturity_role, volume_threshold, count(*) AS n_chains, count(*) < $vp_min_chains_group AS low_sample,
       round(count(*) FILTER (WHERE status = 'ok') * 1.0 / count(*), 6) AS ok_share, median(iv) FILTER (WHERE status = 'ok') AS iv_median
FROM res.vp_chain_results WHERE rate_scenario = 'base' GROUP BY ALL ORDER BY ticker, year, maturity_role, volume_threshold;

-- name: VP_role_comparison
-- description: next-maturity minus current-maturity median iv (vol points) per ticker, DTE group and threshold.
WITH m AS (
    SELECT ticker, maturity_role, dte_group, volume_threshold, median(iv) AS iv_median, count(*) AS n_ok
    FROM res.vp_chain_results WHERE rate_scenario = 'base' AND status = 'ok' GROUP BY ALL
)
SELECT a.ticker, a.dte_group, a.volume_threshold, a.iv_median AS current_role_iv_median, b.iv_median AS next_role_iv_median,
       100 * (b.iv_median - a.iv_median) AS next_minus_current_vol_pts, a.n_ok AS current_role_n_ok, b.n_ok AS next_role_n_ok,
       least(a.n_ok, b.n_ok) < $vp_min_chains_group AS low_sample
FROM m a JOIN m b ON a.ticker = b.ticker AND a.dte_group = b.dte_group AND a.volume_threshold = b.volume_threshold
WHERE a.maturity_role = 'current' AND b.maturity_role = 'next' ORDER BY a.ticker, a.dte_group, a.volume_threshold;

-- name: VP_ticker_comparison
-- description: ticker versus ticker median iv (vol points); never pooled.
WITH m AS (
    SELECT ticker, maturity_role, dte_group, volume_threshold, median(iv) AS iv_median, count(*) AS n_ok
    FROM res.vp_chain_results WHERE rate_scenario = 'base' AND status = 'ok' GROUP BY ALL
)
SELECT a.maturity_role, a.dte_group, a.volume_threshold, a.ticker AS ticker_a, b.ticker AS ticker_b, a.iv_median AS iv_median_a, b.iv_median AS iv_median_b,
       100 * (a.iv_median - b.iv_median) AS a_minus_b_vol_pts, a.n_ok AS n_ok_a, b.n_ok AS n_ok_b, least(a.n_ok, b.n_ok) < $vp_min_chains_group AS low_sample
FROM m a JOIN m b ON a.maturity_role = b.maturity_role AND a.dte_group = b.dte_group AND a.volume_threshold = b.volume_threshold AND a.ticker < b.ticker
ORDER BY a.maturity_role, a.dte_group, a.volume_threshold, ticker_a, ticker_b;

-- name: VP_stability
-- description: day-to-day change of the per-expiry estimate for the same contract expiry on consecutive trading sessions (threshold vp_stability_threshold, base rate, both ok). Large changes are reported, never removed.
WITH s AS (
    SELECT r.ticker, r.maturity_role, r.dte_group, r.normalised_expiry, r.trade_date, r.iv, c.session_idx
    FROM res.vp_chain_results r JOIN res.va_calendar c ON c.trade_date = r.trade_date
    WHERE r.rate_scenario = 'base' AND r.status = 'ok' AND r.volume_threshold = $vp_stability_threshold
),
d AS (
    SELECT *, iv - lag(iv) OVER w AS d_iv, session_idx - lag(session_idx) OVER w AS gap
    FROM s WINDOW w AS (PARTITION BY ticker, normalised_expiry ORDER BY trade_date)
)
SELECT ticker, maturity_role, dte_group, count(*) AS n_changes, count(*) < $vp_min_chains_group AS low_sample,
       100 * median(abs(d_iv)) AS median_abs_change_vol_pts, 100 * quantile_cont(abs(d_iv), 0.95) AS p95_abs_change_vol_pts,
       100 * quantile_cont(abs(d_iv), 0.99) AS p99_abs_change_vol_pts, 100 * max(abs(d_iv)) AS max_abs_change_vol_pts,
       count(*) FILTER (WHERE abs(d_iv) > 0.05) AS n_over_5_vol_pts, count(*) FILTER (WHERE abs(d_iv) > 0.10) AS n_over_10_vol_pts
FROM d WHERE gap = 1 GROUP BY ALL ORDER BY ticker, maturity_role, dte_group;

-- name: VP_iv_context
-- description: context only (frozen IV baseline, read only): model-free iv minus the median near-ATM Black-76 iv of the same ticker, date and expiry (primary band, base rate). Available where the baseline covers the contract.
WITH atm AS (
    SELECT ticker, trade_date, normalised_expiry, median(iv) AS atm_iv
    FROM {{vp_context_iv_table}} WHERE rate_scenario = 'base' AND solver_status = 'OK' AND moneyness_band = 'primary' GROUP BY ALL
)
SELECT v.ticker, v.maturity_role, v.volume_threshold, count(*) AS n_chains, count(*) < $vp_min_chains_group AS low_sample,
       100 * median(v.iv - a.atm_iv) AS median_model_free_minus_atm_vol_pts, 100 * quantile_cont(v.iv - a.atm_iv, 0.05) AS p05_vol_pts,
       100 * quantile_cont(v.iv - a.atm_iv, 0.95) AS p95_vol_pts, median(v.iv / a.atm_iv) AS median_ratio
FROM res.vp_chain_results v JOIN atm a ON a.ticker = v.ticker AND a.trade_date = v.trade_date AND a.normalised_expiry = v.normalised_expiry
WHERE v.rate_scenario = 'base' AND v.status = 'ok' GROUP BY ALL ORDER BY v.ticker, v.maturity_role, v.volume_threshold;
