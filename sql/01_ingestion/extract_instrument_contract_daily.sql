-- table: instrument_contract_daily
-- filter: instrument_key IN staged stg.instruments
-- filter: trade_date within [start_date, end_date]
-- note: source coverage starts Feb 2024; cannot supply historical metadata for the full period
SELECT {{columns}}
FROM {{src}}.instrument_contract_daily
WHERE instrument_key IN (SELECT instrument_key FROM stg.instruments)
  AND trade_date >= CAST($start_date AS DATE)
  AND trade_date <= CAST($end_date AS DATE)
{{order_clause}}
