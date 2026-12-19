-- Canonical futures end-of-day (materialised). Prices come from market_data_daily joined to instruments
-- (futures_analytics has no futures price column in the known DDL); analytics fields are
-- carried alongside for cross-checks.
CREATE OR REPLACE TABLE canon.fut_eod AS
SELECT
    upper(trim(i.ticker)) AS ticker,
    CAST(m.trade_date AS DATE) AS trade_date,
    CAST(i.expiry AS DATE) AS expiry,
    date_diff('day', CAST(m.trade_date AS DATE), CAST(i.expiry AS DATE)) AS days_to_expiry,
    i.instrument_key,
    CAST(m.close AS DOUBLE) AS close,
    CAST(m.last AS DOUBLE) AS last,
    CAST(m.settlement_price AS DOUBLE) AS settlement_price,
    m.volume,
    m.open_interest,
    CAST(fa.underlying_price AS DOUBLE) AS analytics_underlying_price,
    CAST(fa.basis AS DOUBLE) AS analytics_basis
FROM stg.market_data_daily m
JOIN stg.instruments i
  ON i.instrument_key = m.instrument_key
 AND i.instrument_type = '{{future_type}}'
LEFT JOIN stg.futures_analytics fa
  ON upper(trim(fa.ticker)) = upper(trim(i.ticker))
 AND CAST(fa.expiry AS DATE) = CAST(i.expiry AS DATE)
 AND CAST(fa.trade_date AS DATE) = CAST(m.trade_date AS DATE);
