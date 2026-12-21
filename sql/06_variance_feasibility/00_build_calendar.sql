-- name: va_calendar
-- table: res.va_calendar
-- description: NSE trading-session calendar = distinct trade dates present in the index and futures canonical tables. session_idx is a dense 1..N index over sessions; weekend sessions (e.g. Budget Saturdays) are kept if the data has them.
CREATE OR REPLACE TABLE res.va_calendar AS
WITH src AS (
    SELECT trade_date, ticker, 'idx' AS src FROM {{va_cal_idx_view}} WHERE trade_date IS NOT NULL
    UNION ALL
    SELECT trade_date, ticker, 'fut' AS src FROM {{va_cal_fut_view}} WHERE trade_date IS NOT NULL
)
SELECT trade_date,
       row_number() OVER (ORDER BY trade_date) AS session_idx,
       isodow(trade_date) AS isodow,
       count(DISTINCT ticker) FILTER (WHERE src = 'idx') AS n_idx_tickers,
       count(*) FILTER (WHERE src = 'fut') AS n_fut_rows
FROM src
GROUP BY trade_date
ORDER BY trade_date
