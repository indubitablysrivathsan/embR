-- name: va_chain
-- table: res.va_chain
-- description: one row per option chain = (ticker, window, trade_date, normalised_expiry), with forward, maturity, raw strike counts and an ATM-straddle scale proxy sigma_sqrt_t_proxy = straddle / (sqrt(2/pi) * F) from the priced call/put pair nearest the forward (an order-of-magnitude yardstick for strike range only; not an IV).
CREATE OR REPLACE TABLE res.va_chain AS
WITH atm AS (
    SELECT ticker, win, trade_date, normalised_expiry, strike AS atm_strike, straddle, atm_offset_pct
    FROM (
        SELECT c.ticker, c.win, c.trade_date, c.normalised_expiry, c.strike, c.close + p.close AS straddle,
               abs(c.strike - c.F) / c.F AS atm_offset_pct,
               row_number() OVER (PARTITION BY c.ticker, c.win, c.trade_date, c.normalised_expiry
                                  ORDER BY abs(c.strike - c.F), c.strike) AS rn
        FROM res.va_obs c
        JOIN res.va_obs p ON p.ticker = c.ticker AND p.win = c.win AND p.trade_date = c.trade_date
                         AND p.normalised_expiry = c.normalised_expiry AND p.strike = c.strike AND p.option_type = $put_code
        WHERE c.option_type = $call_code AND c.is_priced AND p.is_priced AND c.F > 0
    ) WHERE rn = 1
)
SELECT o.ticker, o.win, o.trade_date, o.normalised_expiry,
       any_value(o.near_expiry) AS near_expiry, any_value(o.dte_sessions) AS dte_sessions, any_value(o.dte_bucket) AS dte_bucket,
       CASE WHEN any_value(o.dte_sessions) IS NULL THEN 'unknown' WHEN any_value(o.dte_sessions) <= 5 THEN '0-5'
            WHEN any_value(o.dte_sessions) <= 15 THEN '6-15' ELSE '16+' END AS dte_group,
       any_value(o.cycle_current_expiry) AS cycle_current_expiry, any_value(o.cycle_next_expiry) AS cycle_next_expiry,
       any_value(o.F) AS F, any_value(o.window_start_expiry) AS window_start_expiry, any_value(o.window_end_expiry) AS window_end_expiry,
       o.F IS NOT NULL AS has_forward,
       count(*) AS n_contracts, count(DISTINCT o.strike) AS n_strikes,
       min(o.strike) AS min_strike, max(o.strike) AS max_strike,
       count(DISTINCT o.strike) FILTER (WHERE o.side = 'otm_put') AS n_otm_put_strikes,
       count(DISTINCT o.strike) FILTER (WHERE o.side = 'otm_call') AS n_otm_call_strikes,
       count(DISTINCT o.strike) FILTER (WHERE o.side = 'otm_put' AND o.is_priced) AS n_otm_put_priced,
       count(DISTINCT o.strike) FILTER (WHERE o.side = 'otm_call' AND o.is_priced) AS n_otm_call_priced,
       any_value(a.atm_strike) AS atm_strike, any_value(a.straddle) AS atm_straddle, any_value(a.atm_offset_pct) AS atm_offset_pct,
       any_value(a.straddle) / (sqrt(2.0 / pi()) * any_value(o.F)) AS sigma_sqrt_t_proxy
FROM res.va_obs o
LEFT JOIN atm a ON a.ticker = o.ticker AND a.win = o.win AND a.trade_date = o.trade_date AND a.normalised_expiry = o.normalised_expiry
GROUP BY o.ticker, o.win, o.trade_date, o.normalised_expiry, o.F IS NOT NULL
ORDER BY o.ticker, o.win, o.trade_date, o.normalised_expiry;

-- name: va_chain_liq
-- table: res.va_chain_liq
-- description: per chain AND per volume threshold (va_volume_thresholds; 0 = priced only): the OTM strip that would be available under that filter, its extent in % of forward and in ATM-straddle standard deviations, and the largest gap between adjacent qualifying strikes. Chains without a matched forward are excluded here and reported in A_expiry_matching. Nothing is interpolated.
CREATE OR REPLACE TABLE res.va_chain_liq AS
WITH thr AS (SELECT unnest(CAST($va_volume_thresholds AS INTEGER[])) AS min_volume),
base AS (
    SELECT c.*, t.min_volume FROM res.va_chain c CROSS JOIN thr t WHERE c.has_forward AND c.F > 0
),
q AS (
    SELECT o.ticker, o.win, o.trade_date, o.normalised_expiry, t.min_volume, o.strike, o.side, o.F
    FROM res.va_obs o CROSS JOIN thr t
    WHERE o.F > 0 AND o.is_priced AND coalesce(o.volume, 0) >= t.min_volume AND o.side IN ('otm_put', 'otm_call', 'atm')
),
agg AS (
    SELECT ticker, win, trade_date, normalised_expiry, min_volume,
           count(DISTINCT strike) FILTER (WHERE side = 'otm_put') AS n_otm_puts,
           count(DISTINCT strike) FILTER (WHERE side = 'otm_call') AS n_otm_calls,
           count(DISTINCT strike) FILTER (WHERE side = 'atm') AS n_atm,
           min(strike) FILTER (WHERE side = 'otm_put') AS min_put_strike,
           max(strike) FILTER (WHERE side = 'otm_call') AS max_call_strike
    FROM q GROUP BY ALL
),
strikes AS (SELECT DISTINCT ticker, win, trade_date, normalised_expiry, min_volume, strike, F FROM q),
gaps AS (
    SELECT ticker, win, trade_date, normalised_expiry, min_volume,
           max((strike - lag_strike) / F) AS max_gap_pct, count(*) FILTER (WHERE lag_strike IS NOT NULL) AS n_gaps
    FROM (SELECT *, lag(strike) OVER (PARTITION BY ticker, win, trade_date, normalised_expiry, min_volume ORDER BY strike) AS lag_strike
          FROM strikes)
    GROUP BY ALL
)
SELECT b.ticker, b.win, b.trade_date, b.normalised_expiry, b.near_expiry, b.dte_sessions, b.dte_bucket, b.dte_group,
       b.cycle_current_expiry, b.cycle_next_expiry, b.F,
       b.min_volume, b.sigma_sqrt_t_proxy, b.atm_offset_pct,
       coalesce(a.n_otm_puts, 0) AS n_otm_puts, coalesce(a.n_otm_calls, 0) AS n_otm_calls, coalesce(a.n_atm, 0) AS n_atm,
       a.min_put_strike, a.max_call_strike,
       a.min_put_strike / b.F - 1 AS put_lo_moneyness, a.max_call_strike / b.F - 1 AS call_hi_moneyness,
       CASE WHEN b.sigma_sqrt_t_proxy > 0 AND a.min_put_strike > 0 THEN ln(b.F / a.min_put_strike) / b.sigma_sqrt_t_proxy END AS put_range_sd,
       CASE WHEN b.sigma_sqrt_t_proxy > 0 AND a.max_call_strike > 0 THEN ln(a.max_call_strike / b.F) / b.sigma_sqrt_t_proxy END AS call_range_sd,
       g.max_gap_pct, coalesce(g.n_gaps, 0) AS n_gaps
FROM base b
LEFT JOIN agg a ON a.ticker = b.ticker AND a.win = b.win AND a.trade_date = b.trade_date
               AND a.normalised_expiry = b.normalised_expiry AND a.min_volume = b.min_volume
LEFT JOIN gaps g ON g.ticker = b.ticker AND g.win = b.win AND g.trade_date = b.trade_date
                AND g.normalised_expiry = b.normalised_expiry AND g.min_volume = b.min_volume
ORDER BY b.ticker, b.win, b.trade_date, b.normalised_expiry, b.min_volume
