-- table: fo_volatility
-- filter: ticker IN universe tickers
-- filter: trade_date within [start_date, end_date]
SELECT {{columns}}
FROM {{src}}.fo_volatility
WHERE ticker IN (SELECT unnest($tickers))
  AND trade_date >= CAST($start_date AS DATE)
  AND trade_date <= CAST($end_date AS DATE)
{{order_clause}}
