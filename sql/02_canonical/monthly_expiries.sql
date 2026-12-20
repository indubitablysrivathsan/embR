-- Monthly expiry calendar derived from futures contracts.
-- Options are retained only when their expiry exactly matches a futures expiry.

CREATE OR REPLACE VIEW canon.monthly_expiries AS
WITH fut AS (
    SELECT ticker, expiry,
           min(trade_date) AS fut_first_trade_date,
           max(trade_date) AS fut_last_trade_date,
           count(DISTINCT trade_date) AS fut_n_trade_dates
    FROM canon.fut_eod
    GROUP BY ticker, expiry
), opt AS (
    SELECT ticker, expiry,
           min(trade_date) AS first_trade_date,
           max(trade_date) AS last_trade_date,
           count(DISTINCT trade_date) AS n_trade_dates,
           count(*) AS n_rows
    FROM canon.opt_eod
    GROUP BY ticker, expiry
)
SELECT
    f.ticker,
    f.expiry,
    TRUE AS is_month_last_expiry,
    dayname(f.expiry) AS expiry_weekday,
    o.first_trade_date,
    o.last_trade_date,
    coalesce(o.n_trade_dates, 0) AS n_trade_dates,
    coalesce(o.n_rows, 0) AS n_rows,
    TRUE AS has_futures,
    o.expiry IS NOT NULL AS has_options,
    f.fut_n_trade_dates
FROM fut f
INNER JOIN opt o USING (ticker, expiry);