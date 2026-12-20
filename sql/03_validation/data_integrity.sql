-- Every block returns (ticker, metric, value, status, detail); status in INFO / WARN / FAIL.

-- name: opt_duplicate_keys
-- table: canon.opt_eod
SELECT ticker, 'duplicate_rows_on_key' AS metric, sum(n - 1)::DOUBLE AS value,
       CASE WHEN sum(n - 1) > 0 THEN 'FAIL' ELSE 'INFO' END AS status,
       'key = ticker, trade_date, expiry, strike, option_type' AS detail
FROM (SELECT ticker, count(*) AS n FROM canon.opt_eod GROUP BY ticker, trade_date, expiry, strike, option_type)
GROUP BY ticker;

-- name: fut_duplicate_keys
-- table: canon.fut_eod
SELECT ticker, 'duplicate_rows_on_key', coalesce(sum(n - 1), 0)::DOUBLE,
       CASE WHEN sum(n - 1) > 0 THEN 'FAIL' ELSE 'INFO' END,
       'key = ticker, trade_date, expiry (join fan-out from instruments/analytics shows up here)'
FROM (SELECT ticker, count(*) AS n FROM canon.fut_eod GROUP BY ticker, trade_date, expiry)
GROUP BY ticker;

-- name: idx_duplicate_keys
-- table: canon.idx_eod
SELECT coalesce(ticker, '(unmapped)'), 'duplicate_rows_on_key', sum(n - 1)::DOUBLE,
       CASE WHEN sum(n - 1) > 0 THEN 'FAIL' ELSE 'INFO' END,
       'key = index_name, trade_date'
FROM (SELECT ticker, count(*) AS n FROM canon.idx_eod GROUP BY ticker, index_name, trade_date)
GROUP BY ticker;

-- name: idx_calendar_nonempty
-- table: canon.idx_eod
SELECT '(all)', 'idx_eod_distinct_dates', count(DISTINCT trade_date)::DOUBLE,
       CASE WHEN count(*) = 0 THEN 'FAIL' ELSE 'INFO' END,
       'reference trading calendar for gap checks comes from market_activity_index'
FROM canon.idx_eod;

-- name: opt_null_shares
-- table: canon.opt_eod
WITH t AS (
    SELECT ticker, count(*)::DOUBLE AS n,
           count(*) FILTER (WHERE trade_date IS NULL) AS k_trade_date,
           count(*) FILTER (WHERE expiry IS NULL) AS k_expiry,
           count(*) FILTER (WHERE strike IS NULL) AS k_strike,
           count(*) FILTER (WHERE option_type IS NULL) AS k_option_type,
           count(*) FILTER (WHERE underlying_price IS NULL) AS k_underlying_price,
           count(*) FILTER (WHERE close IS NULL) AS k_close,
           count(*) FILTER (WHERE last IS NULL) AS k_last,
           count(*) FILTER (WHERE settlement_price IS NULL) AS k_settlement_price,
           count(*) FILTER (WHERE volume IS NULL) AS k_volume,
           count(*) FILTER (WHERE open_interest IS NULL) AS k_open_interest
    FROM canon.opt_eod GROUP BY ticker
), u AS (
    SELECT ticker, 'null_share_' || col AS metric, k / n AS value, col IN ('trade_date', 'expiry', 'strike', 'option_type') AS is_key
    FROM t UNPIVOT (k FOR col IN (k_trade_date AS 'trade_date', k_expiry AS 'expiry', k_strike AS 'strike',
        k_option_type AS 'option_type', k_underlying_price AS 'underlying_price', k_close AS 'close', k_last AS 'last',
        k_settlement_price AS 'settlement_price', k_volume AS 'volume', k_open_interest AS 'open_interest'))
)
SELECT ticker, metric, value,
       CASE WHEN is_key AND value > 0 THEN 'FAIL' WHEN value > $null_share_warn THEN 'WARN' ELSE 'INFO' END,
       'null share of rows'
FROM u;

-- name: opt_value_ranges
-- table: canon.opt_eod
SELECT ticker, m.metric, m.value::DOUBLE, CASE WHEN m.value > 0 THEN 'WARN' ELSE 'INFO' END, 'row count violating the rule'
FROM (
    SELECT ticker,
           count(*) FILTER (WHERE close < 0) AS neg_close,
           count(*) FILTER (WHERE volume < 0) AS neg_volume,
           count(*) FILTER (WHERE open_interest < 0) AS neg_open_interest,
           count(*) FILTER (WHERE strike <= 0) AS nonpositive_strike,
           count(*) FILTER (WHERE expiry < trade_date) AS expiry_before_trade_date,
           count(*) FILTER (WHERE 
               CASE 
                   WHEN option_type = 'CE' THEN close > underlying_price
                   WHEN option_type = 'PE' THEN close > strike
               END
           ) AS close_above_theoretical_bound
    FROM canon.opt_eod GROUP BY ticker
) t, LATERAL (
    SELECT * FROM (VALUES ('rows_negative_close', neg_close), ('rows_negative_volume', neg_volume),
        ('rows_negative_open_interest', neg_open_interest), ('rows_nonpositive_strike', nonpositive_strike),
        ('rows_expiry_before_trade_date', expiry_before_trade_date), ('rows_close_above_theoretical_bound', close_above_theoretical_bound)
    ) v(metric, value)
) m;

-- name: opt_option_type_values
-- table: canon.opt_eod
SELECT ticker, 'option_type_value[' || coalesce(option_type, 'NULL') || ']', count(*)::DOUBLE,
       CASE WHEN option_type IN ($call_code, $put_code) THEN 'INFO' ELSE 'WARN' END,
       'distinct option_type values after trim/upper; codes in config/methodology.yaml'
FROM canon.opt_eod GROUP BY ticker, option_type;

-- name: opt_vs_options_analytics
-- table: canon.opt_eod vs stg.options_analytics
-- description: independent cross-check of the per-strike table against the per-expiry aggregate table
WITH a AS (
    SELECT upper(trim(ticker)) AS ticker, CAST(trade_date AS DATE) AS trade_date, CAST(expiry AS DATE) AS expiry,
           underlying_price AS a_u, ce_oi, pe_oi
    FROM stg.options_analytics
), o AS (
    SELECT ticker, trade_date, expiry, median(underlying_price) AS o_u,
           sum(open_interest) FILTER (WHERE option_type = $call_code) AS o_ce,
           sum(open_interest) FILTER (WHERE option_type = $put_code) AS o_pe
    FROM canon.opt_eod GROUP BY ticker, trade_date, expiry
), j AS (
    SELECT a.ticker, (o.ticker IS NOT NULL) AS matched, a.a_u, o.o_u, a.ce_oi, o.o_ce, a.pe_oi, o.o_pe
    FROM a LEFT JOIN o USING (ticker, trade_date, expiry)
), r AS (
    SELECT ticker, avg(matched::INT) AS share_matched,
           avg((abs(a_u / o_u - 1) <= $underlying_rel_diff_warn)::INT) FILTER (WHERE matched AND o_u > 0 AND a_u IS NOT NULL) AS share_underlying_agree,
           avg((abs(ce_oi - o_ce) <= $oi_match_tol)::INT) FILTER (WHERE matched AND ce_oi IS NOT NULL AND o_ce IS NOT NULL) AS share_ce_oi_agree,
           avg((abs(pe_oi - o_pe) <= $oi_match_tol)::INT) FILTER (WHERE matched AND pe_oi IS NOT NULL AND o_pe IS NOT NULL) AS share_pe_oi_agree
    FROM j GROUP BY ticker
)
SELECT ticker, m.metric, m.value, CASE WHEN m.value < $agreement_warn_share THEN 'WARN' ELSE 'INFO' END,
       'options_analytics (ticker, date, expiry) rows vs per-strike aggregates from market_data_daily'
FROM r, LATERAL (SELECT * FROM (VALUES ('share_expiry_rows_found_in_opt_eod', share_matched),
     ('share_underlying_price_agree', share_underlying_agree), ('share_ce_oi_agree', share_ce_oi_agree),
     ('share_pe_oi_agree', share_pe_oi_agree)) v(metric, value)) m
WHERE m.value IS NOT NULL;
