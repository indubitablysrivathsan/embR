-- Estimator-policy sensitivity (K0 vs wing liquidity), strike-gap diagnostics, sample comparability and determinism fingerprint.
-- Policies: baseline (existing: K0 legs must pass the volume threshold), k0_two_leg (both K0 legs need a positive close, no volume filter at K0), k0_any_leg (any positive-close K0 leg, single leg flagged).
-- The volume threshold applies to the OTM wings in every policy. Extra policies run at the base rate only. Every paired comparison reports: n_eligible (all chains in the group),
-- n_ok_a / n_ok_b (successes under each side), n_common (the common successful sample on which paired differences are computed), n_gained (ok only under b) and n_lost (ok only under a).
-- Gap buckets are REPORTING categories, not cut-offs; nothing is filtered or interpolated.

-- name: VPX_policy_status
-- description: success and failure counts per K0 policy, ticker, maturity role and volume threshold (base rate).
SELECT k0_policy, ticker, maturity_role, volume_threshold, count(*) AS n_eligible, count(*) FILTER (WHERE status = 'ok') AS n_ok,
       round(count(*) FILTER (WHERE status = 'ok') * 1.0 / count(*), 6) AS ok_share, count(*) FILTER (WHERE failure_class = 'invalid_input') AS n_invalid_input,
       count(*) FILTER (WHERE failure_class = 'insufficient_data') AS n_insufficient_data, count(*) FILTER (WHERE failure_class = 'mathematical') AS n_mathematical,
       count(*) FILTER (WHERE status = 'ok' AND k0_single_leg) AS n_ok_k0_single_leg, count(*) FILTER (WHERE status = 'ok' AND k0_leg_below_threshold) AS n_ok_k0_leg_below_threshold,
       count(*) FILTER (WHERE status = 'ok' AND warning_count > 0) AS n_ok_with_warnings, count(*) < $vp_min_chains_group AS low_sample
FROM res.vp_policy_all GROUP BY ALL ORDER BY ticker, maturity_role, volume_threshold, k0_policy;

-- name: VPX_policy_failures
-- description: failure reasons per policy (base rate).
SELECT r.k0_policy, r.ticker, r.maturity_role, r.volume_threshold, r.failure_class, r.failure_reason, count(*) AS n_chains,
       round(count(*) * 1.0 / any_value(t.n), 6) AS share_of_eligible
FROM res.vp_policy_all r JOIN (SELECT k0_policy, ticker, maturity_role, volume_threshold, count(*) AS n FROM res.vp_policy_all GROUP BY ALL) t
  ON t.k0_policy = r.k0_policy AND t.ticker = r.ticker AND t.maturity_role = r.maturity_role AND t.volume_threshold = r.volume_threshold
WHERE r.status = 'failed' GROUP BY r.k0_policy, r.ticker, r.maturity_role, r.volume_threshold, r.failure_class, r.failure_reason
ORDER BY r.ticker, r.maturity_role, r.volume_threshold, r.k0_policy, n_chains DESC, r.failure_class, r.failure_reason;

-- name: VPX_policy_warnings
-- description: quality warnings on successful chains per policy (share of successful chains).
WITH w AS (SELECT k0_policy, ticker, maturity_role, volume_threshold, unnest(string_split(warnings, '|')) AS warning FROM res.vp_policy_all WHERE status = 'ok' AND warnings <> ''),
g AS (SELECT k0_policy, ticker, maturity_role, volume_threshold, count(*) AS n_ok FROM res.vp_policy_all WHERE status = 'ok' GROUP BY ALL)
SELECT w.k0_policy, w.ticker, w.maturity_role, w.volume_threshold, w.warning, count(*) AS n_chains, any_value(g.n_ok) AS n_ok, round(count(*) * 1.0 / any_value(g.n_ok), 6) AS share
FROM w JOIN g USING (k0_policy, ticker, maturity_role, volume_threshold) GROUP BY ALL ORDER BY ALL;

-- name: VPX_policy_paired
-- description: policy a versus policy b on the same chains and threshold, by DTE group: eligible sample, successes, common sample, gained and lost chains, and paired differences (b - a) on the common sample.
WITH p AS (SELECT * FROM res.vp_policy_all),
j AS (
    SELECT a.k0_policy AS policy_a, b.k0_policy AS policy_b, a.ticker, a.maturity_role, a.dte_group, a.volume_threshold, a.status AS status_a, b.status AS status_b,
           a.iv AS iv_a, b.iv AS iv_b, a.variance AS var_a, b.variance AS var_b
    FROM p a JOIN p b ON a.ticker = b.ticker AND a.trade_date = b.trade_date AND a.normalised_expiry = b.normalised_expiry AND a.volume_threshold = b.volume_threshold
    WHERE (a.k0_policy = 'baseline' AND b.k0_policy IN ('k0_two_leg', 'k0_any_leg')) OR (a.k0_policy = 'k0_two_leg' AND b.k0_policy = 'k0_any_leg')
)
SELECT policy_a, policy_b, ticker, maturity_role, dte_group, volume_threshold, count(*) AS n_eligible, count(*) FILTER (WHERE status_a = 'ok') AS n_ok_a,
       count(*) FILTER (WHERE status_b = 'ok') AS n_ok_b, count(*) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS n_common,
       count(*) FILTER (WHERE status_a <> 'ok' AND status_b = 'ok') AS n_gained, count(*) FILTER (WHERE status_a = 'ok' AND status_b <> 'ok') AS n_lost,
       count(*) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') < $vp_min_chains_group AS low_sample,
       100 * median(iv_b - iv_a) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_iv_diff_vol_pts,
       100 * quantile_cont(iv_b - iv_a, 0.05) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p05_iv_diff_vol_pts,
       100 * quantile_cont(iv_b - iv_a, 0.95) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p95_iv_diff_vol_pts,
       100 * median(abs(iv_b - iv_a)) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_abs_iv_diff_vol_pts,
       100 * quantile_cont(abs(iv_b - iv_a), 0.99) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p99_abs_iv_diff_vol_pts,
       100 * max(abs(iv_b - iv_a)) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS max_abs_iv_diff_vol_pts,
       median(var_b / var_a) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_variance_ratio_b_over_a,
       quantile_cont(var_b / var_a, 0.05) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p05_variance_ratio, quantile_cont(var_b / var_a, 0.95) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p95_variance_ratio
FROM j GROUP BY ALL ORDER BY policy_a, policy_b, ticker, maturity_role, dte_group, volume_threshold;

-- name: VPX_policy_overview
-- description: the same comparison pooled over DTE groups, one row per policy pair, ticker, maturity role and threshold: the input for a K0 / wing liquidity policy decision (no policy is selected here).
WITH p AS (SELECT * FROM res.vp_policy_all),
j AS (
    SELECT a.k0_policy AS policy_a, b.k0_policy AS policy_b, a.ticker, a.maturity_role, a.volume_threshold, a.status AS status_a, b.status AS status_b,
           a.iv AS iv_a, b.iv AS iv_b, a.variance AS var_a, b.variance AS var_b
    FROM p a JOIN p b ON a.ticker = b.ticker AND a.trade_date = b.trade_date AND a.normalised_expiry = b.normalised_expiry AND a.volume_threshold = b.volume_threshold
    WHERE (a.k0_policy = 'baseline' AND b.k0_policy IN ('k0_two_leg', 'k0_any_leg')) OR (a.k0_policy = 'k0_two_leg' AND b.k0_policy = 'k0_any_leg')
)
SELECT policy_a, policy_b, ticker, maturity_role, volume_threshold, count(*) AS n_eligible, count(*) FILTER (WHERE status_a = 'ok') AS n_ok_a, count(*) FILTER (WHERE status_b = 'ok') AS n_ok_b,
       count(*) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS n_common, count(*) FILTER (WHERE status_a <> 'ok' AND status_b = 'ok') AS n_gained,
       count(*) FILTER (WHERE status_a = 'ok' AND status_b <> 'ok') AS n_lost,
       round(count(*) FILTER (WHERE status_a <> 'ok' AND status_b = 'ok') * 1.0 / count(*), 6) AS gained_share_of_eligible,
       round(count(*) FILTER (WHERE status_a = 'ok' AND status_b <> 'ok') * 1.0 / count(*), 6) AS lost_share_of_eligible,
       100 * median(iv_b - iv_a) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_iv_diff_vol_pts,
       100 * median(abs(iv_b - iv_a)) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_abs_iv_diff_vol_pts,
       100 * quantile_cont(abs(iv_b - iv_a), 0.95) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p95_abs_iv_diff_vol_pts,
       median(var_b / var_a) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_variance_ratio_b_over_a,
       count(*) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') < $vp_min_chains_group AS low_sample
FROM j GROUP BY ALL ORDER BY policy_a, policy_b, ticker, maturity_role, volume_threshold;

-- name: VPX_policy_transitions
-- description: what happens to each baseline outcome under each new policy (status and failure reason pairs), per ticker, role and threshold.
SELECT p.k0_policy AS policy, b.ticker, b.maturity_role, b.volume_threshold, b.status AS baseline_status, coalesce(b.failure_reason, '') AS baseline_reason,
       p.status AS policy_status, coalesce(p.failure_reason, '') AS policy_reason, count(*) AS n_chains
FROM res.vp_chain_results b JOIN res.vp_policy_results p ON p.ticker = b.ticker AND p.trade_date = b.trade_date AND p.normalised_expiry = b.normalised_expiry
     AND p.volume_threshold = b.volume_threshold
WHERE b.rate_scenario = 'base' GROUP BY ALL ORDER BY b.ticker, b.maturity_role, b.volume_threshold, policy, n_chains DESC, baseline_status, baseline_reason, policy_status, policy_reason;

-- name: VPX_single_leg_k0
-- description: single-leg K0 tested separately: chains where k0_any_leg succeeds with ONE usable K0 leg (flagged), and how their estimates compare with baseline on the common sample.
SELECT p.ticker, p.maturity_role, p.volume_threshold, count(*) AS n_single_leg_ok, count(*) FILTER (WHERE b.status = 'ok') AS n_baseline_ok_too, count(*) FILTER (WHERE b.status <> 'ok') AS n_gained_vs_baseline,
       count(*) FILTER (WHERE b.status = 'ok') < $vp_min_chains_group AS low_sample,
       100 * median(p.iv - b.iv) FILTER (WHERE b.status = 'ok') AS median_iv_diff_vol_pts, 100 * median(abs(p.iv - b.iv)) FILTER (WHERE b.status = 'ok') AS median_abs_iv_diff_vol_pts,
       100 * quantile_cont(abs(p.iv - b.iv), 0.95) FILTER (WHERE b.status = 'ok') AS p95_abs_iv_diff_vol_pts,
       median(p.k0_premium) AS median_k0_premium, count(*) FILTER (WHERE p.k0_leg_below_threshold) AS n_k0_leg_below_threshold
FROM res.vp_policy_results p JOIN res.vp_chain_results b ON b.ticker = p.ticker AND b.trade_date = p.trade_date AND b.normalised_expiry = p.normalised_expiry
     AND b.volume_threshold = p.volume_threshold AND b.rate_scenario = 'base'
WHERE p.k0_policy = 'k0_any_leg' AND p.status = 'ok' AND p.k0_single_leg GROUP BY ALL ORDER BY p.ticker, p.maturity_role, p.volume_threshold;

-- name: VPX_threshold_paired
-- description: threshold b stricter than a, per K0 policy, with full comparability (eligible, successes, common sample, gained, lost) and paired differences on the common sample.
WITH p AS (SELECT * FROM res.vp_policy_all),
j AS (
    SELECT x.k0_policy AS policy, x.ticker, x.maturity_role, x.dte_group, x.volume_threshold AS thr_a, y.volume_threshold AS thr_b, x.status AS status_a, y.status AS status_b,
           x.iv AS iv_a, y.iv AS iv_b, x.variance AS var_a, y.variance AS var_b
    FROM p x JOIN p y ON x.k0_policy = y.k0_policy AND x.ticker = y.ticker AND x.trade_date = y.trade_date AND x.normalised_expiry = y.normalised_expiry AND x.volume_threshold < y.volume_threshold
)
SELECT policy, ticker, maturity_role, dte_group, thr_a, thr_b, count(*) AS n_eligible, count(*) FILTER (WHERE status_a = 'ok') AS n_ok_a, count(*) FILTER (WHERE status_b = 'ok') AS n_ok_b,
       count(*) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS n_common, count(*) FILTER (WHERE status_a <> 'ok' AND status_b = 'ok') AS n_gained,
       count(*) FILTER (WHERE status_a = 'ok' AND status_b <> 'ok') AS n_lost, count(*) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') < $vp_min_chains_group AS low_sample,
       100 * median(iv_b - iv_a) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_iv_diff_vol_pts,
       100 * median(abs(iv_b - iv_a)) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_abs_iv_diff_vol_pts,
       100 * quantile_cont(abs(iv_b - iv_a), 0.95) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS p95_abs_iv_diff_vol_pts,
       median(var_b / var_a) FILTER (WHERE status_a = 'ok' AND status_b = 'ok') AS median_variance_ratio_b_over_a
FROM j GROUP BY ALL ORDER BY policy, ticker, maturity_role, dte_group, thr_a, thr_b;

-- name: VPX_zero_volume_effect
-- description: exposure to zero-volume strikes at threshold 0 (priced only) and the paired effect of removing them (threshold 1 minus threshold 0, baseline, common sample).
SELECT a.ticker, a.maturity_role, a.dte_group, count(*) AS n_ok_at_0, count(*) FILTER (WHERE b.status = 'ok') AS n_common, count(*) FILTER (WHERE b.status <> 'ok') AS n_lost_at_1,
       count(*) FILTER (WHERE b.status = 'ok') < $vp_min_chains_group AS low_sample,
       median(a.n_zero_volume_strikes) AS zero_volume_strikes_median, quantile_cont(a.n_zero_volume_strikes, 0.95) AS zero_volume_strikes_p95,
       median(a.share_strip_zero_volume) AS strip_share_zero_volume_median, quantile_cont(a.share_strip_zero_volume, 0.95) AS strip_share_zero_volume_p95,
       100 * median(b.iv - a.iv) FILTER (WHERE b.status = 'ok') AS median_iv_diff_1_minus_0_vol_pts, 100 * quantile_cont(b.iv - a.iv, 0.05) FILTER (WHERE b.status = 'ok') AS p05_iv_diff_vol_pts,
       median(b.variance / a.variance) FILTER (WHERE b.status = 'ok') AS median_variance_ratio_1_over_0
FROM res.vp_chain_results a JOIN res.vp_chain_results b ON a.ticker = b.ticker AND a.trade_date = b.trade_date AND a.normalised_expiry = b.normalised_expiry
     AND a.rate = b.rate AND b.volume_threshold = 1 WHERE a.rate_scenario = 'base' AND a.volume_threshold = 0 AND a.status = 'ok' GROUP BY ALL ORDER BY ticker, maturity_role, dte_group;

-- name: VPX_gap_summary
-- description: strike-gap diagnostics of successful strips per policy: largest adjacent gap in strike units, as % of the forward and in multiples of the normal listed strike interval (modal gap between listed strikes within +/- vp_normal_interval_band of F); how much of the strip sum is carried by interval width beyond the normal grid (a decomposition, not a correction).
SELECT k0_policy, ticker, maturity_role, dte_group, volume_threshold, count(*) AS n_ok, count(*) < $vp_min_chains_group AS low_sample,
       median(normal_strike_interval) AS normal_interval_median, median(max_gap) AS max_gap_median, quantile_cont(max_gap, 0.95) AS max_gap_p95, max(max_gap) AS max_gap_max,
       median(max_gap_pct) AS max_gap_pct_median, quantile_cont(max_gap_pct, 0.95) AS max_gap_pct_p95,
       median(max_gap_multiple) AS max_gap_multiple_median, quantile_cont(max_gap_multiple, 0.95) AS max_gap_multiple_p95, max(max_gap_multiple) AS max_gap_multiple_max,
       count(*) FILTER (WHERE n_gaps_above_normal > 0) AS n_with_any_gap_above_normal, round(count(*) FILTER (WHERE n_gaps_above_normal > 0) * 1.0 / count(*), 6) AS share_with_gap_above_normal,
       median(n_gaps_above_normal) AS gaps_above_normal_median, median(gap_excess_share_of_strip) AS gap_excess_strip_share_median,
       quantile_cont(gap_excess_share_of_strip, 0.95) AS gap_excess_strip_share_p95
FROM res.vp_policy_all WHERE status = 'ok' GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, volume_threshold, k0_policy;

-- name: VPX_gap_effect
-- description: do large gaps change the estimate? Common successful chains between threshold a and a stricter b (baseline policy), bucketed by the b-strip gap multiple (buckets are reporting categories): paired iv and variance differences and the median share of the strip sum due to gap-widened intervals.
WITH p AS (SELECT * FROM res.vp_chain_results WHERE rate_scenario = 'base'),
j AS (
    SELECT x.ticker, x.maturity_role, x.dte_group, x.volume_threshold AS thr_a, y.volume_threshold AS thr_b,
           CASE WHEN y.max_gap_multiple IS NULL THEN 'unknown' WHEN y.max_gap_multiple <= 1.000000001 THEN '1x (no gap above normal)' WHEN y.max_gap_multiple <= 2 THEN '(1,2]x'
                WHEN y.max_gap_multiple <= 5 THEN '(2,5]x' ELSE '>5x' END AS gap_bucket_b,
           x.iv AS iv_a, y.iv AS iv_b, x.variance AS var_a, y.variance AS var_b, y.gap_excess_share_of_strip AS excess_b
    FROM p x JOIN p y ON x.ticker = y.ticker AND x.trade_date = y.trade_date AND x.normalised_expiry = y.normalised_expiry AND x.volume_threshold < y.volume_threshold
    WHERE x.status = 'ok' AND y.status = 'ok'
)
SELECT ticker, maturity_role, dte_group, thr_a, thr_b, gap_bucket_b, count(*) AS n_common, count(*) < $vp_min_chains_group AS low_sample,
       100 * median(iv_b - iv_a) AS median_iv_diff_vol_pts, 100 * median(abs(iv_b - iv_a)) AS median_abs_iv_diff_vol_pts, 100 * quantile_cont(abs(iv_b - iv_a), 0.95) AS p95_abs_iv_diff_vol_pts,
       median(var_b / var_a) AS median_variance_ratio_b_over_a, median(excess_b) AS median_gap_excess_strip_share_b
FROM j GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, thr_a, thr_b, gap_bucket_b;

-- name: VPX_gap_examples
-- description: chain-level examples with the largest gap multiples (baseline policy, base rate, threshold vp_gap_example_threshold), with the estimate at every threshold; strike-level rows are in VP_gap_examples_strikes.csv.
WITH piv AS (
    SELECT ticker, trade_date, normalised_expiry, max(iv) FILTER (WHERE volume_threshold = 0) AS iv_thr_0, max(iv) FILTER (WHERE volume_threshold = 1) AS iv_thr_1,
           max(iv) FILTER (WHERE volume_threshold = 10) AS iv_thr_10, max(iv) FILTER (WHERE volume_threshold = 100) AS iv_thr_100, max(iv) FILTER (WHERE volume_threshold = 1000) AS iv_thr_1000
    FROM res.vp_chain_results WHERE rate_scenario = 'base' GROUP BY ALL
)
SELECT r.ticker, r.maturity_role, r.trade_date, r.normalised_expiry, r.dte_sessions, r.volume_threshold, r.forward, r.k0, r.n_strikes, r.normal_strike_interval, r.max_gap, r.max_gap_pct,
       r.max_gap_multiple, r.max_gap_lower_moneyness, r.n_gaps_above_normal, r.gap_excess_share_of_strip, r.iv, p.iv_thr_0, p.iv_thr_1, p.iv_thr_10, p.iv_thr_100, p.iv_thr_1000
FROM res.vp_chain_results r JOIN piv p ON p.ticker = r.ticker AND p.trade_date = r.trade_date AND p.normalised_expiry = r.normalised_expiry
WHERE r.rate_scenario = 'base' AND r.status = 'ok' AND r.volume_threshold = $vp_gap_example_threshold AND r.max_gap_multiple IS NOT NULL
QUALIFY row_number() OVER (PARTITION BY r.ticker, r.maturity_role ORDER BY r.max_gap_multiple DESC, r.trade_date DESC, r.normalised_expiry) <= $vp_gap_examples_per_group
ORDER BY r.ticker, r.maturity_role, r.max_gap_multiple DESC, r.trade_date DESC, r.normalised_expiry;

-- name: VP_run_fingerprint
-- description: determinism fingerprint: row counts, successes, rounded variance sums and an md5 of the ordered (key, status, reason, rounded variance) rows per table, policy, rate scenario and threshold. Two runs on the same data must match exactly.
WITH u AS (
    SELECT 'vp_chain_results' AS table_name, * FROM res.vp_chain_results
    UNION ALL BY NAME SELECT 'vp_policy_results' AS table_name, * FROM res.vp_policy_results
)
SELECT table_name, k0_policy, rate_scenario, volume_threshold, count(*) AS n_rows, count(*) FILTER (WHERE status = 'ok') AS n_ok, round(sum(variance), 9) AS variance_sum,
       md5(string_agg(concat_ws('|', ticker, maturity_role, CAST(trade_date AS VARCHAR), CAST(normalised_expiry AS VARCHAR), status, coalesce(failure_reason, ''),
                                coalesce(CAST(round(variance, 12) AS VARCHAR), '')), chr(10) ORDER BY ticker, maturity_role, trade_date, normalised_expiry)) AS row_md5
FROM u GROUP BY ALL ORDER BY ALL;

-- name: VP_input_fingerprint
-- description: fingerprint of the INPUTS the estimator read: row count and an md5 over the sorted per-row md5s of res.va_obs and res.va_calendar, so two runs can be told apart as different inputs or different outputs.
WITH h AS (
    SELECT 'va_obs' AS table_name, md5(concat_ws('|', ticker, win, coalesce(CAST(trade_date AS VARCHAR), 'NULL'), coalesce(CAST(normalised_expiry AS VARCHAR), 'NULL'),
           coalesce(CAST(cycle_current_expiry AS VARCHAR), 'NULL'), coalesce(CAST(cycle_next_expiry AS VARCHAR), 'NULL'), coalesce(CAST(strike AS VARCHAR), 'NULL'), coalesce(option_type, 'NULL'),
           coalesce(CAST(close AS VARCHAR), 'NULL'), coalesce(CAST(volume AS VARCHAR), 'NULL'), coalesce(CAST(prev_close AS VARCHAR), 'NULL'), coalesce(CAST(prev_gap_sessions AS VARCHAR), 'NULL'),
           coalesce(CAST(F AS VARCHAR), 'NULL'), coalesce(CAST(dte_sessions AS VARCHAR), 'NULL'), coalesce(CAST(dte_calendar_days AS VARCHAR), 'NULL'))) AS row_hash
    FROM res.va_obs
    UNION ALL
    SELECT 'va_calendar', md5(concat_ws('|', CAST(trade_date AS VARCHAR), CAST(session_idx AS VARCHAR), session_source)) FROM res.va_calendar
)
SELECT table_name, count(*) AS n_rows, md5(string_agg(row_hash, '' ORDER BY row_hash)) AS content_md5 FROM h GROUP BY table_name ORDER BY table_name;
