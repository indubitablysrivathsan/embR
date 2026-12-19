-- Expiry calendar derived from OBSERVED OPTION expiries (not from futures, so futures can be
-- validated against it). is_month_last_expiry = last observed expiry of the calendar month; this
-- depends on observation completeness and is audited in 03_validation/futures_basis.sql.
CREATE OR REPLACE VIEW canon.monthly_expiries AS
WITH opt AS (
    SELECT ticker, expiry,
           min(trade_date) AS first_trade_date, max(trade_date) AS last_trade_date,
           count(DISTINCT trade_date) AS n_trade_dates, count(*) AS n_rows
    FROM canon.opt_eod
    GROUP BY ticker, expiry
), fut AS (
    SELECT ticker, expiry, count(DISTINCT trade_date) AS fut_n_trade_dates
    FROM canon.fut_eod
    GROUP BY ticker, expiry
)
SELECT
    o.ticker, o.expiry,
    o.expiry = max(o.expiry) OVER (PARTITION BY o.ticker, year(o.expiry), month(o.expiry)) AS is_month_last_expiry,
    dayname(o.expiry) AS expiry_weekday,
    o.first_trade_date, o.last_trade_date, o.n_trade_dates, o.n_rows,
    f.fut_n_trade_dates IS NOT NULL AS has_futures,
    coalesce(f.fut_n_trade_dates, 0) AS fut_n_trade_dates
FROM opt o
LEFT JOIN fut f USING (ticker, expiry);
