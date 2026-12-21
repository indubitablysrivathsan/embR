-- IV validation checks over res.iv_contract_daily (one run, see $iv_run_id). Read-only SELECTs; each block becomes one CSV.
-- Unit conventions: *_pct = percent, *_vol_pts = percentage points of annualised vol (IV 0.16 = 16%).
-- Quality flags overlap; do not sum them as mutually exclusive categories. Nothing here filters or repairs the data.

-- name: reconciliation
-- description: candidates, eligible and solved rows per ticker and band (base rate).
SELECT ticker, moneyness_band, count(*) AS n_candidates,
       count(*) FILTER (WHERE iv_eligible) AS n_eligible,
       count(*) FILTER (WHERE solver_status = 'OK') AS n_solved,
       round(100.0 * count(*) FILTER (WHERE solver_status = 'OK') / nullif(count(*) FILTER (WHERE iv_eligible), 0), 4) AS solved_pct_of_eligible
FROM res.iv_contract_daily
WHERE run_id = $iv_run_id AND rate_scenario = 'base'
GROUP BY ALL ORDER BY ALL;

-- name: status_summary
SELECT ticker, moneyness_band, option_type, solver_status, count(*) AS n_rows
FROM res.iv_contract_daily
WHERE run_id = $iv_run_id AND rate_scenario = 'base'
GROUP BY ALL ORDER BY ALL;

-- name: bound_violations
-- description: eligible rows that failed a theoretical bound (retained and flagged, never repaired). shortfall = premium - discounted lower bound.
SELECT ticker, trade_date, normalised_expiry, dte_norm, strike, option_type, moneyness_band,
       premium, lower_bound, premium - lower_bound AS shortfall, volume, open_interest, settlement_price, last,
       flag_thin_volume, flag_settle_close_diverge, parity_flag
FROM res.iv_contract_daily
WHERE run_id = $iv_run_id AND rate_scenario = 'base' AND solver_status IN ('BELOW_LOWER_BOUND', 'ABOVE_UPPER_BOUND')
ORDER BY shortfall;

-- name: rate_sensitivity
-- description: |IV(scenario) - IV(base)| in vol points among rows solved in both scenarios.
SELECT b.ticker, b.moneyness_band, s.rate_scenario, count(*) AS n_rows,
       round(100 * median(abs(s.iv - b.iv)), 5) AS median_abs_diff_vol_pts,
       round(100 * quantile_cont(abs(s.iv - b.iv), 0.95), 5) AS p95_abs_diff_vol_pts,
       round(100 * max(abs(s.iv - b.iv)), 5) AS max_abs_diff_vol_pts
FROM res.iv_contract_daily b
JOIN res.iv_contract_daily s ON s.run_id = b.run_id AND s.iv_row_id = b.iv_row_id
WHERE b.run_id = $iv_run_id AND b.rate_scenario = 'base' AND b.solver_status = 'OK'
  AND s.rate_scenario IN ('low', 'high') AND s.solver_status = 'OK'
GROUP BY ALL ORDER BY ALL;

-- name: iv_distribution
SELECT ticker, moneyness_band, option_type, count(*) AS n_rows,
       round(100 * quantile_cont(iv, 0.05), 3) AS p05_pct, round(100 * median(iv), 3) AS median_pct,
       round(100 * avg(iv), 3) AS mean_pct, round(100 * quantile_cont(iv, 0.95), 3) AS p95_pct, round(100 * max(iv), 3) AS max_pct
FROM res.iv_contract_daily
WHERE run_id = $iv_run_id AND rate_scenario = 'base' AND solver_status = 'OK'
GROUP BY ALL ORDER BY ALL;

-- name: extreme_iv_by_dte
-- description: extreme-IV counts by normalised DTE bucket; flag columns count flagged rows among the extremes (overlapping).
SELECT ticker,
       CASE WHEN dte_norm <= 2 THEN '0-2' WHEN dte_norm <= 7 THEN '3-7' WHEN dte_norm <= 14 THEN '8-14'
            WHEN dte_norm <= 30 THEN '15-30' ELSE '30+' END AS dte_bucket,
       count(*) AS n_rows,
       count(*) FILTER (WHERE iv > $iv_val_extreme_iv_low) AS n_iv_gt_low,
       count(*) FILTER (WHERE iv > $iv_val_extreme_iv_high) AS n_iv_gt_high,
       count(*) FILTER (WHERE iv > $iv_val_extreme_iv_low AND flag_thin_volume) AS n_gt_low_thin_volume,
       count(*) FILTER (WHERE iv > $iv_val_extreme_iv_low AND parity_flag = 'extreme') AS n_gt_low_extreme_parity,
       count(*) FILTER (WHERE iv > $iv_val_extreme_iv_high AND flag_thin_volume) AS n_gt_high_thin_volume,
       count(*) FILTER (WHERE iv > $iv_val_extreme_iv_high AND parity_flag = 'extreme') AS n_gt_high_extreme_parity
FROM res.iv_contract_daily
WHERE run_id = $iv_run_id AND rate_scenario = 'base' AND solver_status = 'OK'
GROUP BY ALL ORDER BY ticker, min(dte_norm);

-- name: extreme_iv_by_month
-- description: months with the most rows above the high IV threshold (regime concentration).
SELECT ticker, strftime(trade_date, '%Y-%m') AS month, count(*) AS n_iv_gt_high,
       round(100 * max(iv), 2) AS max_iv_pct, min(dte_norm) AS min_dte, max(dte_norm) AS max_dte
FROM res.iv_contract_daily
WHERE run_id = $iv_run_id AND rate_scenario = 'base' AND solver_status = 'OK' AND iv > $iv_val_extreme_iv_high
GROUP BY ALL ORDER BY n_iv_gt_high DESC, ticker, month;

-- name: temporal_continuity
-- description: fixed-contract IV change between consecutive observed sessions, clustered by event date (trade_date of the later observation) and session gap, using the index trading calendar. Clusters are reported, never removed.
-- Grouping is by DATE, not month: a one-day repricing is averaged away by a monthly median (v1 of this check made that mistake and missed May 2019 and Jan 2025).
WITH sess AS (
    SELECT trade_date, row_number() OVER (ORDER BY trade_date) AS session_idx
    FROM (SELECT DISTINCT trade_date FROM canon.idx_eod WHERE trade_date IS NOT NULL)
),
obs AS (
    SELECT c.ticker, c.option_type, c.instrument_key, c.trade_date, c.iv, s.session_idx
    FROM res.iv_contract_daily c JOIN sess s USING (trade_date)
    WHERE c.run_id = $iv_run_id AND c.rate_scenario = 'base' AND c.solver_status = 'OK'
),
chg AS (
    SELECT ticker, option_type, trade_date,
           session_idx - lag(session_idx) OVER w AS session_gap,
           iv - lag(iv) OVER w AS d_iv
    FROM obs WINDOW w AS (PARTITION BY instrument_key ORDER BY trade_date)
)
SELECT ticker, trade_date AS event_date, session_gap, count(*) AS n_contracts,
       count(*) FILTER (WHERE option_type = 'CE') AS n_calls, count(*) FILTER (WHERE option_type = 'PE') AS n_puts,
       round(100 * median(d_iv), 3) AS median_change_vol_pts,
       round(100 * quantile_cont(d_iv, 0.25), 3) AS p25_change_vol_pts,
       round(100 * quantile_cont(d_iv, 0.75), 3) AS p75_change_vol_pts
FROM chg
WHERE session_gap BETWEEN 1 AND $iv_val_max_session_gap
GROUP BY ALL
HAVING count(*) >= $iv_val_jump_min_contracts AND abs(median(d_iv)) * 100 >= $iv_val_jump_vol_pts
ORDER BY abs(median(d_iv)) DESC, ticker, event_date;
