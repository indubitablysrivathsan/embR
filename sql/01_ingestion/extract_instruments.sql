-- table: instruments
-- filter: instrument_type IN (index options, index futures)
-- filter: ticker IN universe tickers
SELECT {{columns}}
FROM {{src}}.instruments
WHERE instrument_type IN (SELECT unnest($instrument_types))
  AND ticker IN (SELECT unnest($tickers))
{{order_clause}}
