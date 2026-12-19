-- name: chain_coverage
-- table: res.chain_coverage
-- description: per ticker x trade_date x expiry x sample counts of eligible OTM strikes per side and strike continuity.
-- Samples: price_eligible (close > floor), oi_qualified (+OI > 0), strict_liquidity (+volume/trade-count minimums).
-- OTM is provisional and spot-relative: calls strike > underlying, puts strike < underlying (ATM excluded).
CREATE OR REPLACE TABLE res.chain_coverage AS
WITH o AS (
    SELECT ticker, trade_date, expiry, days_to_expiry, strike, option_type, underlying_price, close,
           (close IS NOT NULL AND close > $price_floor) AS f_price,
           (close IS NOT NULL AND close > $price_floor AND coalesce(open_interest, 0) > 0) AS f_oi,
           (close IS NOT NULL AND close > $price_floor AND coalesce(open_interest, 0) > 0
              AND coalesce(volume, 0) >= $min_volume_strict
              AND coalesce(trade_count, 0) >= $min_trade_count_strict) AS f_strict
    FROM canon.opt_eod
    WHERE option_type IN ($call_code, $put_code) AND strike IS NOT NULL
),
chain AS (
    SELECT ticker, trade_date, expiry, any_value(days_to_expiry) AS days_to_expiry,
           median(underlying_price) AS underlying_price,
           count(DISTINCT strike) AS n_strikes, min(strike) AS min_strike, max(strike) AS max_strike,
           count(*) FILTER (WHERE close IS NOT NULL AND close <= $price_floor) AS n_rows_at_floor
    FROM o GROUP BY ticker, trade_date, expiry
),
spacing AS (
    SELECT ticker, trade_date, expiry, median(strike - prev) AS median_spacing
    FROM (SELECT ticker, trade_date, expiry, strike,
                 lag(strike) OVER (PARTITION BY ticker, trade_date, expiry ORDER BY strike) AS prev
          FROM (SELECT DISTINCT ticker, trade_date, expiry, strike FROM o))
    WHERE prev IS NOT NULL
    GROUP BY ticker, trade_date, expiry
),
samples(sample) AS (VALUES ('price_eligible'), ('oi_qualified'), ('strict_liquidity')),
elig AS (
    SELECT o.ticker, o.trade_date, o.expiry, o.strike, o.option_type, s.sample, c.underlying_price AS u
    FROM o
    JOIN chain c USING (ticker, trade_date, expiry)
    CROSS JOIN samples s
    WHERE (s.sample = 'price_eligible' AND o.f_price)
       OR (s.sample = 'oi_qualified' AND o.f_oi)
       OR (s.sample = 'strict_liquidity' AND o.f_strict)
),
otm AS (
    SELECT *,
           CASE WHEN option_type = $call_code AND strike > u THEN 'call'
                WHEN option_type = $put_code AND strike < u THEN 'put' END AS side
    FROM elig
),
gaps AS (
    SELECT ticker, trade_date, expiry, sample, side, strike,
           strike - lag(strike) OVER (PARTITION BY ticker, trade_date, expiry, sample, side ORDER BY strike) AS gap
    FROM (SELECT DISTINCT ticker, trade_date, expiry, sample, side, strike FROM otm WHERE side IS NOT NULL)
),
agg AS (
    SELECT ticker, trade_date, expiry, sample,
           count(*) FILTER (WHERE side = 'call') AS n_otm_calls,
           count(*) FILTER (WHERE side = 'put') AS n_otm_puts,
           max(gap) FILTER (WHERE side = 'call') AS max_gap_calls,
           max(gap) FILTER (WHERE side = 'put') AS max_gap_puts
    FROM gaps GROUP BY ticker, trade_date, expiry, sample
)
SELECT c.ticker, c.trade_date, c.expiry, c.days_to_expiry, c.underlying_price,
       c.n_strikes, c.min_strike, c.max_strike, sp.median_spacing, c.n_rows_at_floor,
       coalesce(me.is_month_last_expiry, FALSE) AS is_month_last_expiry,
       sm.sample,
       coalesce(a.n_otm_calls, 0) AS n_otm_calls,
       coalesce(a.n_otm_puts, 0) AS n_otm_puts,
       a.max_gap_calls / sp.median_spacing AS max_gap_steps_calls,
       a.max_gap_puts / sp.median_spacing AS max_gap_steps_puts
FROM chain c
CROSS JOIN samples sm
LEFT JOIN spacing sp USING (ticker, trade_date, expiry)
LEFT JOIN agg a ON a.ticker = c.ticker AND a.trade_date = c.trade_date AND a.expiry = c.expiry AND a.sample = sm.sample
LEFT JOIN canon.monthly_expiries me ON me.ticker = c.ticker AND me.expiry = c.expiry;
