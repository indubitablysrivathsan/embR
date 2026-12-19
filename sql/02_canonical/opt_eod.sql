-- Canonical per-strike option end-of-day quotes: market_data_daily joined to instruments (index options).
-- options_analytics is a per-expiry aggregate and is used only for cross-checks (see 03_validation).
-- Source values are preserved; only names, types and key normalisation are standardised.
-- Materialised as a table: validation queries scan it many times.
CREATE OR REPLACE TABLE canon.opt_eod AS
SELECT
    upper(trim(i.ticker)) AS ticker,
    CAST(m.trade_date AS DATE) AS trade_date,
    CAST(i.expiry AS DATE) AS expiry,
    date_diff('day', CAST(m.trade_date AS DATE), CAST(i.expiry AS DATE)) AS days_to_expiry,
    CAST(i.strike AS DOUBLE) AS strike,
    upper(trim(i.option_type)) AS option_type,
    i.option_type AS option_type_raw,
    i.instrument_key,
    i.instrument_name,
    i.series,
    CAST(m.underlying_price AS DOUBLE) AS underlying_price,
    CAST(m.close AS DOUBLE) AS close,
    CAST(m.last AS DOUBLE) AS last,
    CAST(m.settlement_price AS DOUBLE) AS settlement_price,
    m.volume,
    m.trade_count,
    m.open_interest
FROM stg.market_data_daily m
JOIN stg.instruments i
  ON i.instrument_key = m.instrument_key
 AND i.instrument_type = '{{option_type}}';
