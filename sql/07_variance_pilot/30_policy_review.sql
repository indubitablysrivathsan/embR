-- Read-only review queries over the tables of an existing pilot run (res.vp_chain_results, res.vp_policy_results, res.va_calendar). Nothing is re-estimated and no policy is selected.
-- Base rate only. "common" = ok under baseline and k0_two_leg; "recovered" = ok under k0_two_leg, failed under baseline, at the same volume threshold.

-- name: VPR_k0_common_change
-- description: k0_two_leg minus baseline on the common sample, split by how baseline priced K0. Chains where baseline already used both legs are identical by construction, so a pooled median hides the chains that do change.
SELECT b.ticker, b.maturity_role, b.volume_threshold, CASE WHEN b.k0_single_leg THEN 'baseline_used_one_k0_leg' ELSE 'baseline_used_both_k0_legs' END AS baseline_k0,
       count(*) AS n_common, count(*) FILTER (WHERE abs(t.iv - b.iv) <= 1e-12) AS n_identical,
       100 * median(t.iv - b.iv) AS median_iv_diff_vol_pts, 100 * quantile_cont(t.iv - b.iv, 0.05) AS p05_iv_diff_vol_pts, 100 * quantile_cont(t.iv - b.iv, 0.95) AS p95_iv_diff_vol_pts,
       100 * median(abs(t.iv - b.iv)) AS median_abs_iv_diff_vol_pts, 100 * max(abs(t.iv - b.iv)) AS max_abs_iv_diff_vol_pts,
       count(*) FILTER (WHERE abs(t.iv - b.iv) > 0.005) AS n_abs_over_half_vol_pt, count(*) FILTER (WHERE abs(t.iv - b.iv) > 0.01) AS n_abs_over_1_vol_pt,
       count(*) < $vp_min_chains_group AS low_sample
FROM res.vp_chain_results b JOIN res.vp_policy_results t ON t.ticker = b.ticker AND t.trade_date = b.trade_date AND t.normalised_expiry = b.normalised_expiry AND t.volume_threshold = b.volume_threshold
WHERE b.rate_scenario = 'base' AND t.k0_policy = 'k0_two_leg' AND b.status = 'ok' AND t.status = 'ok'
GROUP BY ALL ORDER BY ALL;

-- name: VPR_recovered_quality
-- description: quality of recovered chains beside common chains, both measured on their k0_two_leg strips, within ticker, role, DTE group and threshold.
WITH j AS (
    SELECT t.*, CASE WHEN b.status = 'ok' THEN 'common' ELSE 'recovered' END AS cohort
    FROM res.vp_policy_results t JOIN res.vp_chain_results b ON t.ticker = b.ticker AND t.trade_date = b.trade_date AND t.normalised_expiry = b.normalised_expiry AND t.volume_threshold = b.volume_threshold
    WHERE b.rate_scenario = 'base' AND t.k0_policy = 'k0_two_leg' AND t.status = 'ok'
)
SELECT ticker, maturity_role, dte_group, volume_threshold, cohort, count(*) AS n_chains, count(*) < $vp_min_chains_group AS low_sample,
       100 * quantile_cont(iv, 0.05) AS iv_p05, 100 * median(iv) AS iv_median, 100 * quantile_cont(iv, 0.95) AS iv_p95,
       median(dte_sessions) AS dte_sessions_median, median(n_strikes) AS n_strikes_median, median(n_put_strikes) AS n_put_median, median(n_call_strikes) AS n_call_median,
       median(put_lowest_moneyness) AS put_lowest_moneyness_median, median(call_highest_moneyness) AS call_highest_moneyness_median,
       median(max_gap_multiple) AS max_gap_multiple_median, quantile_cont(max_gap_multiple, 0.95) AS max_gap_multiple_p95,
       median(gap_excess_share_of_strip) AS gap_excess_share_median, quantile_cont(gap_excess_share_of_strip, 0.95) AS gap_excess_share_p95,
       median(share_beyond_5pct) AS share_beyond_5pct_median, median(contrib_k0 / strip_sum) AS k0_share_of_strip_median, median(stale_share) AS stale_share_median
FROM j GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, volume_threshold, cohort;

-- name: VPR_recovered_continuity
-- description: do recovered chains move like common chains from one session to the next? Absolute iv change between consecutive sessions of the same expiry under k0_two_leg, by the cohorts of the two days.
WITH j AS (
    SELECT t.ticker, t.maturity_role, t.dte_group, t.volume_threshold, t.normalised_expiry, t.trade_date, t.iv, c.session_idx, b.status <> 'ok' AS recovered
    FROM res.vp_policy_results t JOIN res.vp_chain_results b ON t.ticker = b.ticker AND t.trade_date = b.trade_date AND t.normalised_expiry = b.normalised_expiry AND t.volume_threshold = b.volume_threshold
    JOIN res.va_calendar c ON c.trade_date = t.trade_date
    WHERE b.rate_scenario = 'base' AND t.k0_policy = 'k0_two_leg' AND t.status = 'ok'
),
d AS (
    SELECT *, iv - lag(iv) OVER w AS d_iv, session_idx - lag(session_idx) OVER w AS step, lag(recovered) OVER w AS prev_recovered
    FROM j WINDOW w AS (PARTITION BY ticker, normalised_expiry, volume_threshold ORDER BY trade_date)
)
SELECT ticker, maturity_role, dte_group, volume_threshold,
       CASE WHEN recovered AND prev_recovered THEN 'recovered_to_recovered' WHEN recovered OR prev_recovered THEN 'mixed' ELSE 'common_to_common' END AS pair_type,
       count(*) AS n_changes, count(*) < $vp_min_chains_group AS low_sample, 100 * median(abs(d_iv)) AS median_abs_change_vol_pts,
       100 * quantile_cont(abs(d_iv), 0.95) AS p95_abs_change_vol_pts, count(*) FILTER (WHERE abs(d_iv) > 0.05) AS n_over_5_vol_pts
FROM d WHERE step = 1 GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, volume_threshold, pair_type;

-- name: VPR_threshold_common
-- description: thresholds 1, 10 and 100 under k0_two_leg on ONE common sample (chains ok at all three), with each threshold's coverage, gap exposure, wing reach and contribution shares.
WITH p AS (SELECT * FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' AND volume_threshold IN (1, 10, 100)),
common AS (SELECT ticker, trade_date, normalised_expiry FROM p GROUP BY ALL HAVING count(*) FILTER (WHERE status = 'ok') = 3),
j AS (SELECT p.*, c.ticker IS NOT NULL AS in_common FROM p LEFT JOIN common c ON c.ticker = p.ticker AND c.trade_date = p.trade_date AND c.normalised_expiry = p.normalised_expiry)
SELECT ticker, maturity_role, dte_group, volume_threshold, count(*) AS n_eligible, count(*) FILTER (WHERE status = 'ok') AS n_ok, count(*) FILTER (WHERE in_common) AS n_common_all_three,
       count(*) FILTER (WHERE in_common) < $vp_min_chains_group AS low_sample,
       100 * median(iv) FILTER (WHERE in_common) AS iv_median, 100 * quantile_cont(iv, 0.95) FILTER (WHERE in_common) AS iv_p95, 100 * quantile_cont(iv, 0.99) FILTER (WHERE in_common) AS iv_p99,
       median(n_strikes) FILTER (WHERE in_common) AS n_strikes_median,
       median(put_lowest_moneyness) FILTER (WHERE in_common) AS put_lowest_moneyness_median, median(call_highest_moneyness) FILTER (WHERE in_common) AS call_highest_moneyness_median,
       median(max_gap_multiple) FILTER (WHERE in_common) AS max_gap_multiple_median, quantile_cont(max_gap_multiple, 0.95) FILTER (WHERE in_common) AS max_gap_multiple_p95,
       median(gap_excess_share_of_strip) FILTER (WHERE in_common) AS gap_excess_share_median, quantile_cont(gap_excess_share_of_strip, 0.95) FILTER (WHERE in_common) AS gap_excess_share_p95,
       median(share_beyond_5pct) FILTER (WHERE in_common) AS share_beyond_5pct_median, median(share_beyond_10pct) FILTER (WHERE in_common) AS share_beyond_10pct_median,
       median(stale_share) FILTER (WHERE in_common) AS stale_share_median
FROM j GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, volume_threshold;

-- name: VPR_threshold_tails
-- description: paired iv differences (stricter minus looser) between thresholds 1, 10 and 100 under k0_two_leg on the same three-way common sample, including the tails.
WITH w AS (
    SELECT ticker, trade_date, normalised_expiry, any_value(maturity_role) AS maturity_role, any_value(dte_group) AS dte_group,
           max(iv) FILTER (WHERE volume_threshold = 1) AS iv_1, max(iv) FILTER (WHERE volume_threshold = 10) AS iv_10, max(iv) FILTER (WHERE volume_threshold = 100) AS iv_100
    FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' AND volume_threshold IN (1, 10, 100)
    GROUP BY ticker, trade_date, normalised_expiry HAVING count(*) FILTER (WHERE status = 'ok') = 3
),
l AS (
    SELECT ticker, maturity_role, dte_group, 1 AS thr_a, 10 AS thr_b, iv_10 - iv_1 AS d FROM w
    UNION ALL SELECT ticker, maturity_role, dte_group, 10, 100, iv_100 - iv_10 FROM w
    UNION ALL SELECT ticker, maturity_role, dte_group, 1, 100, iv_100 - iv_1 FROM w
)
SELECT ticker, maturity_role, dte_group, thr_a, thr_b, count(*) AS n_common, count(*) < $vp_min_chains_group AS low_sample,
       100 * quantile_cont(d, 0.05) AS p05_iv_diff_vol_pts, 100 * median(d) AS median_iv_diff_vol_pts, 100 * quantile_cont(d, 0.95) AS p95_iv_diff_vol_pts,
       100 * quantile_cont(abs(d), 0.99) AS p99_abs_iv_diff_vol_pts, 100 * max(abs(d)) AS max_abs_iv_diff_vol_pts,
       count(*) FILTER (WHERE abs(d) > 0.01) AS n_abs_over_1_vol_pt, count(*) FILTER (WHERE abs(d) > 0.05) AS n_abs_over_5_vol_pts
FROM l GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, thr_a, thr_b;
