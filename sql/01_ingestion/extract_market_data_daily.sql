-- table: market_data_daily
-- filter: instrument_key IN staged stg.instruments (index options and futures of the universe)
-- filter: trade_date within [start_date, end_date]
SELECT {{columns}}
FROM {{src}}.market_data_daily
WHERE instrument_key IN (SELECT instrument_key FROM stg.instruments)
  AND trade_date >= CAST($start_date AS DATE)
  AND trade_date <= CAST($end_date AS DATE)
{{order_clause}}
