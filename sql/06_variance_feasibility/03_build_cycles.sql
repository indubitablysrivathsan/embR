-- name: va_cycles
-- table: res.va_cycles
-- description: one row per (ticker, monthly cycle). A cycle is the pair (C = current monthly expiry, N = next monthly expiry); every chain belongs to exactly one cycle (the cycle whose C is the current monthly expiry on that date), so pooling chains across cycles never double counts. The three phases of the pair are: (1) C during its own cycle = role 'current' chains of this cycle; (2) N during the current cycle = role 'next' chains of this cycle; (3) N during its own cycle = role 'current' chains of the FOLLOWING cycle (N, .). Phase 3 is looked up, not copied.
CREATE OR REPLACE TABLE res.va_cycles AS
WITH base AS (
    SELECT ticker, cycle_current_expiry, max(cycle_next_expiry) AS cycle_next_expiry,
           count(*) FILTER (WHERE win = 'current') AS n_chains_phase1_current_maturity,
           count(*) FILTER (WHERE win = 'next') AS n_chains_phase2_next_maturity_in_current_cycle,
           count(DISTINCT trade_date) FILTER (WHERE win = 'current') AS n_dates_current_role,
           count(DISTINCT trade_date) FILTER (WHERE win = 'next') AS n_dates_next_role,
           min(trade_date) AS first_trade_date, max(trade_date) AS last_trade_date,
           min(dte_sessions) FILTER (WHERE win = 'current') AS dte_min_current_role, max(dte_sessions) FILTER (WHERE win = 'current') AS dte_max_current_role,
           min(dte_sessions) FILTER (WHERE win = 'next') AS dte_min_next_role, max(dte_sessions) FILTER (WHERE win = 'next') AS dte_max_next_role,
           sum(n_contracts) AS n_observations, count(*) AS n_chains,
           count(*) FILTER (WHERE has_forward) AS n_chains_with_forward
    FROM res.va_chain GROUP BY ticker, cycle_current_expiry
)
SELECT b.*, coalesce(p3.n_chains_phase1_current_maturity, 0) AS n_chains_phase3_next_maturity_in_own_cycle,
       b.cycle_current_expiry = min(b.cycle_current_expiry) OVER (PARTITION BY b.ticker) AS is_first_cycle,
       b.cycle_current_expiry = max(b.cycle_current_expiry) OVER (PARTITION BY b.ticker) AS is_last_cycle,
       b.cycle_next_expiry IS NULL AS next_maturity_not_in_windows,
       b.n_chains_phase2_next_maturity_in_current_cycle = 0 AS phase2_absent,
       coalesce(p3.n_chains_phase1_current_maturity, 0) = 0 AS phase3_absent
FROM base b
LEFT JOIN base p3 ON p3.ticker = b.ticker AND p3.cycle_current_expiry = b.cycle_next_expiry
ORDER BY b.ticker, b.cycle_current_expiry;

-- name: va_cycle_strip
-- table: res.va_cycle_strip
-- description: strip metrics per ticker x cycle x maturity role x DTE group x volume threshold (cycle-level results kept, never only pooled). low_sample = fewer than va_min_chains_cycle chains. Truncation: 'worst' = the least extended side (put_lo p90 is the highest lowest-put moneyness; call_hi p10 the lowest highest-call moneyness).
CREATE OR REPLACE TABLE res.va_cycle_strip AS
SELECT ticker, cycle_current_expiry, any_value(cycle_next_expiry) AS cycle_next_expiry, win AS maturity_role, dte_group, min_volume AS volume_threshold,
       count(*) AS n_chains, count(*) < $va_min_chains_cycle AS low_sample,
       quantile_cont(n_otm_puts, 0.1) AS puts_p10, median(n_otm_puts) AS puts_median,
       quantile_cont(n_otm_calls, 0.1) AS calls_p10, median(n_otm_calls) AS calls_median,
       count(*) FILTER (WHERE n_otm_puts > 0 AND n_otm_calls > 0) * 1.0 / count(*) AS share_two_sided,
       median(put_lo_moneyness) FILTER (WHERE n_otm_puts > 0 AND n_otm_calls > 0) AS put_lo_median,
       quantile_cont(put_lo_moneyness, 0.9) FILTER (WHERE n_otm_puts > 0 AND n_otm_calls > 0) AS put_lo_worst_p90,
       median(call_hi_moneyness) FILTER (WHERE n_otm_puts > 0 AND n_otm_calls > 0) AS call_hi_median,
       quantile_cont(call_hi_moneyness, 0.1) FILTER (WHERE n_otm_puts > 0 AND n_otm_calls > 0) AS call_hi_worst_p10,
       median(put_range_sd) AS put_range_sd_median, median(call_range_sd) AS call_range_sd_median,
       median(max_gap_pct) AS max_gap_median, quantile_cont(max_gap_pct, 0.95) AS max_gap_p95,
       count(*) FILTER (WHERE max_gap_pct IS NULL) AS n_chains_without_gap
FROM res.va_chain_liq GROUP BY ticker, cycle_current_expiry, win, dte_group, min_volume
ORDER BY ticker, cycle_current_expiry, maturity_role, dte_group, volume_threshold;

-- name: va_cycle_band
-- table: res.va_cycle_band
-- description: share of chains in a cycle cell whose qualifying OTM strip reaches +/- band of the forward on both sides, per volume threshold.
CREATE OR REPLACE TABLE res.va_cycle_band AS
WITH lv AS (SELECT unnest(CAST($va_band_levels AS DOUBLE[])) AS band)
SELECT c.ticker, c.cycle_current_expiry, any_value(c.cycle_next_expiry) AS cycle_next_expiry, c.win AS maturity_role, c.dte_group,
       c.min_volume AS volume_threshold, l.band, count(*) AS n_chains, count(*) < $va_min_chains_cycle AS low_sample,
       count(*) FILTER (WHERE c.min_put_strike <= c.F * (1 - l.band) AND c.max_call_strike >= c.F * (1 + l.band)) AS n_covering,
       count(*) FILTER (WHERE c.min_put_strike <= c.F * (1 - l.band) AND c.max_call_strike >= c.F * (1 + l.band)) * 1.0 / count(*) AS share_covering
FROM res.va_chain_liq c CROSS JOIN lv l
GROUP BY c.ticker, c.cycle_current_expiry, c.win, c.dte_group, c.min_volume, l.band
ORDER BY c.ticker, c.cycle_current_expiry, maturity_role, c.dte_group, volume_threshold, l.band;

-- name: va_hist_band
-- table: res.va_hist_band
-- description: cross-cycle distribution of cycle-level band coverage per ticker x maturity role x DTE group x volume threshold x band. Cycle statistics use ADEQUATELY SAMPLED cycle cells only (not low_sample); pooled_share is the chain-weighted share over all chains for reference.
CREATE OR REPLACE TABLE res.va_hist_band AS
SELECT ticker, maturity_role, dte_group, volume_threshold, band,
       count(*) AS n_cycles_total, count(*) FILTER (WHERE NOT low_sample) AS n_cycles_adequate,
       sum(n_chains) AS n_chains, sum(n_covering) AS n_chains_covering, sum(n_covering) * 1.0 / sum(n_chains) AS pooled_share,
       min(share_covering) FILTER (WHERE NOT low_sample) AS cycle_share_min,
       quantile_cont(share_covering, 0.1) FILTER (WHERE NOT low_sample) AS cycle_share_p10,
       median(share_covering) FILTER (WHERE NOT low_sample) AS cycle_share_median,
       quantile_cont(share_covering, 0.9) FILTER (WHERE NOT low_sample) AS cycle_share_p90,
       count(*) FILTER (WHERE NOT low_sample AND share_covering >= 0.9) * 1.0 / nullif(count(*) FILTER (WHERE NOT low_sample), 0) AS share_of_cycles_ge_90pct_covered,
       count(*) FILTER (WHERE NOT low_sample AND share_covering >= 0.5) * 1.0 / nullif(count(*) FILTER (WHERE NOT low_sample), 0) AS share_of_cycles_ge_50pct_covered,
       count(*) FILTER (WHERE NOT low_sample AND share_covering = 0) * 1.0 / nullif(count(*) FILTER (WHERE NOT low_sample), 0) AS share_of_cycles_zero_covered
FROM res.va_cycle_band GROUP BY ALL ORDER BY ALL
