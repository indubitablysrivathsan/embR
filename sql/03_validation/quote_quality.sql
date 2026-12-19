-- name: sample_sizes
-- table: canon.opt_eod
-- description: price-eligible, OI-qualified and strict-liquidity samples compared as shares of CE/PE rows
SELECT ticker, m.metric, m.value, 'INFO', 'rows=' || n
FROM (
    SELECT ticker, count(*) AS n,
           avg((close > $price_floor)::INT) AS price_eligible,
           avg((close > $price_floor AND coalesce(open_interest, 0) > 0)::INT) AS oi_qualified,
           avg((close > $price_floor AND coalesce(open_interest, 0) > 0 AND coalesce(volume, 0) >= $min_volume_strict
                AND coalesce(trade_count, 0) >= $min_trade_count_strict)::INT) AS strict_liquidity
    FROM canon.opt_eod WHERE option_type IN ($call_code, $put_code) GROUP BY ticker
) t, LATERAL (SELECT * FROM (VALUES ('share_price_eligible', price_eligible), ('share_oi_qualified', oi_qualified),
     ('share_strict_liquidity', strict_liquidity)) v(metric, value)) m;

-- name: price_floor_and_zero_volume
-- table: canon.opt_eod
SELECT ticker, m.metric, m.value, 'INFO', m.detail
FROM (
    SELECT ticker,
           avg((close <= $price_floor)::INT) FILTER (WHERE close IS NOT NULL) AS at_floor,
           avg((volume = 0)::INT) FILTER (WHERE open_interest > 0) AS zero_vol_given_oi,
           avg((close > $price_floor)::INT) FILTER (WHERE open_interest > 0 AND volume = 0 AND close IS NOT NULL) AS usable_price_given_zero_vol_oi,
           count(*) FILTER (WHERE close IS NULL AND open_interest > 0)::DOUBLE AS missing_close_with_oi
    FROM canon.opt_eod GROUP BY ticker
) t, LATERAL (SELECT * FROM (VALUES
    ('share_close_at_or_below_floor', at_floor, 'among rows with a close'),
    ('share_zero_volume_given_positive_oi', zero_vol_given_oi, 'zero volume does not by itself make a quote unusable'),
    ('share_price_above_floor_given_zero_volume_positive_oi', usable_price_given_zero_vol_oi, 'candidates for stale-but-present quotes'),
    ('rows_missing_close_with_positive_oi', missing_close_with_oi, 'count')
) v(metric, value, detail)) m
WHERE m.value IS NOT NULL;

-- name: stale_close_repeats
-- table: canon.opt_eod
-- description: price-eligible closes identical to the contract's previous observed close, split by traded vs untraded
WITH l AS (
    SELECT ticker, close, volume,
           lag(close) OVER (PARTITION BY ticker, expiry, strike, option_type ORDER BY trade_date) AS prev_close
    FROM canon.opt_eod WHERE close > $price_floor
)
SELECT ticker, m.metric, m.value, 'INFO', 'repeat = close equals previous observed close of the same contract'
FROM (
    SELECT ticker,
           count(*) FILTER (WHERE close = prev_close AND coalesce(volume, 0) = 0)::DOUBLE
               / nullif(count(*) FILTER (WHERE prev_close IS NOT NULL AND coalesce(volume, 0) = 0), 0) AS rep_untraded,
           count(*) FILTER (WHERE close = prev_close AND coalesce(volume, 0) > 0)::DOUBLE
               / nullif(count(*) FILTER (WHERE prev_close IS NOT NULL AND coalesce(volume, 0) > 0), 0) AS rep_traded
    FROM l GROUP BY ticker
) t, LATERAL (SELECT * FROM (VALUES ('share_close_repeat_zero_volume', rep_untraded), ('share_close_repeat_traded', rep_traded)) v(metric, value)) m
WHERE m.value IS NOT NULL;

-- name: settlement_price_semantics
-- table: canon.opt_eod
-- description: settlement_price must NOT be used as an option premium until its meaning is established
WITH s AS (
    SELECT ticker,
           count(*) FILTER (WHERE settlement_price IS NOT NULL) AS n_settle,
           count(*) FILTER (WHERE settlement_price IS NOT NULL AND close IS NOT NULL AND underlying_price > 0
                            AND abs(settlement_price / underlying_price - 1) <= $settlement_underlying_band
                            AND close < 0.5 * underlying_price) AS n_suspicious
    FROM canon.opt_eod GROUP BY ticker
), g AS (
    SELECT ticker, count(*) AS n_groups,
           count(*) FILTER (WHERE n_distinct = 1) AS n_constant
    FROM (SELECT ticker, trade_date, expiry, count(DISTINCT settlement_price) AS n_distinct
          FROM canon.opt_eod WHERE settlement_price IS NOT NULL
          GROUP BY ticker, trade_date, expiry HAVING count(DISTINCT strike) >= 5)
    GROUP BY ticker
)
SELECT s.ticker, 'share_settlement_near_underlying_while_close_small', s.n_suspicious::DOUBLE / nullif(s.n_settle, 0),
       CASE WHEN s.n_suspicious::DOUBLE / nullif(s.n_settle, 0) > $settlement_suspicious_warn_share THEN 'WARN' ELSE 'INFO' END,
       'rows=' || s.n_suspicious || ' of ' || s.n_settle || ' non-null settlement_price rows'
FROM s
UNION ALL
SELECT g.ticker, 'share_chains_with_single_settlement_value', g.n_constant::DOUBLE / g.n_groups,
       CASE WHEN g.n_constant > 0 THEN 'WARN' ELSE 'INFO' END,
       'chains (>=5 strikes) where every strike/side shares one settlement_price: ' || g.n_constant || ' of ' || g.n_groups
FROM g;
