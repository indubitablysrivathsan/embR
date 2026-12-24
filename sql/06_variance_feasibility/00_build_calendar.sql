-- name: va_calendar
-- table: res.va_calendar
-- description: NSE trading-session calendar. 'observed' sessions = distinct trade dates present in the index and futures canonical tables (weekend sessions kept if present). 'scheduled_*' sessions are generated ONLY for dates after the last observed trade date and up to the latest expiry the audit needs, from the declared NSE holiday and special-session lists in config/variance_audit.yaml. Nothing is added inside the observed range.
-- Horizon = the pair's next expiry when a pair is selected, otherwise the latest monthly expiry in the windows view, never later than va_schedule_known_through (the last date the declared holiday list covers).
CREATE OR REPLACE TABLE res.va_calendar AS
WITH src AS (
    SELECT trade_date, ticker, 'idx' AS src FROM {{va_cal_idx_view}} WHERE trade_date IS NOT NULL
    UNION ALL
    SELECT trade_date, ticker, 'fut' AS src FROM {{va_cal_fut_view}} WHERE trade_date IS NOT NULL
),
obs_days AS (
    SELECT trade_date,
           count(DISTINCT ticker) FILTER (WHERE src = 'idx') AS n_idx_tickers,
           count(*) FILTER (WHERE src = 'fut') AS n_fut_rows
    FROM src GROUP BY trade_date
),
lim AS (
    SELECT (SELECT max(trade_date) FROM obs_days) AS last_observed,
           least(coalesce(CAST($va_pair_next_expiry AS DATE),
                          (SELECT max(current_expiry) FROM {{va_windows_view}} WHERE list_contains($tickers, ticker)),
                          (SELECT max(trade_date) FROM obs_days)),
                 CAST($va_schedule_known_through AS DATE)) AS horizon
),
hol AS (SELECT CAST(unnest(CAST($va_scheduled_holidays AS VARCHAR[])) AS DATE) AS d),
spec AS (SELECT CAST(unnest(CAST($va_scheduled_special_sessions AS VARCHAR[])) AS DATE) AS d),
wk AS (
    SELECT CAST(g AS DATE) AS trade_date
    FROM lim, generate_series(lim.last_observed + 1, lim.horizon, INTERVAL 1 DAY) AS t(g)
    WHERE isodow(CAST(g AS DATE)) <= 5 AND CAST(g AS DATE) NOT IN (SELECT d FROM hol)
),
sp AS (
    SELECT s.d AS trade_date FROM spec s, lim
    WHERE s.d > lim.last_observed AND s.d <= lim.horizon AND s.d NOT IN (SELECT trade_date FROM wk)
),
all_days AS (
    SELECT trade_date, n_idx_tickers, n_fut_rows, 'observed' AS session_source FROM obs_days
    UNION ALL SELECT trade_date, 0, 0, 'scheduled_weekday' FROM wk
    UNION ALL SELECT trade_date, 0, 0, 'scheduled_special' FROM sp
)
SELECT trade_date, row_number() OVER (ORDER BY trade_date) AS session_idx, isodow(trade_date) AS isodow,
       n_idx_tickers, n_fut_rows, session_source
FROM all_days ORDER BY trade_date
