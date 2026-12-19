-- table: market_activity_index
-- filter: trade_date within [start_date, end_date]
-- note: all index names are kept (small table) so the ticker->index_name mapping can be audited
SELECT {{columns}}
FROM {{src}}.market_activity_index
WHERE trade_date >= CAST($start_date AS DATE)
  AND trade_date <= CAST($end_date AS DATE)
{{order_clause}}
