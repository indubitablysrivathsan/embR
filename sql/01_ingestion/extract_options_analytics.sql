-- table: options_analytics
-- note: per-expiry aggregate table (underlying_price, pe_oi, ce_oi, pcr, max_pain); no per-strike data
-- filter: ticker IN universe tickers
-- filter: trade_date within [start_date, end_date]
-- filter: instrument_type = index-options code (applied only if the source column exists)
SELECT {{columns}}
FROM {{src}}.options_analytics
WHERE ticker IN (SELECT unnest($tickers))
  AND trade_date >= CAST($start_date AS DATE)
  AND trade_date <= CAST($end_date AS DATE)
  {{type_filter}}
{{order_clause}}
