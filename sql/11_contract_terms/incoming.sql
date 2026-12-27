-- name: incoming
-- Every source term record for the configured tickers and types; raw values kept, expiry normalised as in main.*_eod_normalised.
CREATE OR REPLACE TEMP TABLE ct_incoming AS
SELECT i.instrument_key AS source_instrument_key,
       upper(trim(i.ticker)) AS ticker,
       i.instrument_type,
       CAST(i.expiry AS DATE) AS raw_expiry,
       COALESCE(m.normalised_expiry, CAST(i.expiry AS DATE)) AS normalised_expiry,
       CAST(i.strike AS DOUBLE) AS strike,
       upper(trim(i.option_type)) AS option_type,
       CAST(c.trade_date AS DATE) AS trade_date,
       c.lot_size, c.min_lot, c.margin_pct, c.settlement_method, c.exercise_style
FROM src.instrument_contract_daily c
JOIN src.instruments i ON i.instrument_key = c.instrument_key
LEFT JOIN "ref".expiry_date_map m ON m.ticker = upper(trim(i.ticker)) AND m.raw_expiry = CAST(i.expiry AS DATE)
WHERE i.instrument_type IN ({{types}}) AND upper(trim(i.ticker)) IN ({{tickers}})
