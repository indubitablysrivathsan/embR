-- name: futures_expiry_vs_option_expiry
-- table: canon.fut_eod vs canon.monthly_expiries
-- description: calendar-to-calendar consistency only. NOT independent validation against an exchange expiry calendar.
SELECT ticker, 'share_futures_expiries_found_in_option_expiries', avg(found::INT)::DOUBLE,
       CASE WHEN avg(found::INT) < 1 THEN 'WARN' ELSE 'INFO' END,
       'futures expiries=' || count(*) || '; option calendar is derived from options, futures from instruments'
FROM (SELECT f.ticker, f.expiry, (m.expiry IS NOT NULL) AS found
      FROM (SELECT DISTINCT ticker, expiry FROM canon.fut_eod) f
      LEFT JOIN canon.monthly_expiries m ON m.ticker = f.ticker AND m.expiry = f.expiry)
GROUP BY ticker;

-- name: monthly_option_expiries_without_futures
-- table: canon.monthly_expiries
SELECT ticker, 'monthly_option_expiries_without_futures', count(*) FILTER (WHERE NOT has_futures)::DOUBLE,
       CASE WHEN count(*) FILTER (WHERE NOT has_futures) > 0 THEN 'WARN' ELSE 'INFO' END,
       'of ' || count(*) || ' month-last option expiries'
FROM canon.monthly_expiries WHERE is_month_last_expiry GROUP BY ticker;

-- name: expiry_weekday_distribution
-- table: canon.monthly_expiries
SELECT ticker, 'monthly_expiries year=' || year(expiry) || ' ' || expiry_weekday, count(*)::DOUBLE, 'INFO',
       'weekday of month-last option expiry (calendar changes expected; review manually)'
FROM canon.monthly_expiries WHERE is_month_last_expiry GROUP BY ticker, year(expiry), expiry_weekday;

-- name: option_underlying_vs_spot
-- table: canon.opt_eod vs canon.idx_eod
WITH u AS (SELECT ticker, trade_date, median(underlying_price) AS up FROM canon.opt_eod GROUP BY ticker, trade_date),
     s AS (SELECT ticker, trade_date, median(close) AS spot FROM canon.idx_eod WHERE ticker IS NOT NULL GROUP BY ticker, trade_date),
     j AS (SELECT u.ticker, abs(u.up / s.spot - 1) AS rel FROM u JOIN s USING (ticker, trade_date) WHERE s.spot > 0)
SELECT ticker, m.metric, m.value, m.status, 'relative difference |opt underlying / spot - 1| by date; n_dates=' || n
FROM (SELECT ticker, count(*) AS n, median(rel) AS med, quantile_cont(rel, 0.95) AS p95, max(rel) AS mx,
             avg((rel > $underlying_rel_diff_warn)::INT) AS share_above FROM j GROUP BY ticker) t,
     LATERAL (SELECT * FROM (VALUES ('median_rel_diff', med, 'INFO'), ('p95_rel_diff', p95, 'INFO'), ('max_rel_diff', mx, 'INFO'),
        ('share_dates_above_warn', share_above, CASE WHEN share_above > 0.01 THEN 'WARN' ELSE 'INFO' END)) v(metric, value, status)) m;

-- name: option_underlying_across_expiries
-- table: canon.opt_eod
-- description: if underlying_price differs by expiry on the same date it may be futures-based rather than spot
SELECT ticker, 'share_dates_underlying_differs_across_expiries', avg(((mx - mn) / nullif(mn, 0) > $underlying_rel_diff_warn)::INT)::DOUBLE,
       'INFO', 'n_dates=' || count(*)
FROM (SELECT ticker, trade_date, min(underlying_price) AS mn, max(underlying_price) AS mx
      FROM canon.opt_eod WHERE underlying_price IS NOT NULL GROUP BY ticker, trade_date HAVING count(DISTINCT expiry) > 1)
GROUP BY ticker;

-- name: futures_vs_option_underlying
-- table: canon.fut_eod vs canon.opt_eod
-- description: annualised basis of futures close over the option chain's own underlying_price (same ticker/date/expiry)
WITH u AS (SELECT ticker, trade_date, expiry, median(underlying_price) AS up FROM canon.opt_eod GROUP BY ticker, trade_date, expiry),
     j AS (SELECT f.ticker, (f.close / u.up - 1) * 365.0 / f.days_to_expiry AS ann
           FROM canon.fut_eod f JOIN u USING (ticker, trade_date, expiry)
           WHERE f.close > 0 AND u.up > 0 AND f.days_to_expiry > 0)
SELECT ticker, m.metric, m.value, m.status, 'n=' || n
FROM (SELECT ticker, count(*) AS n, median(ann) AS med, quantile_cont(ann, 0.05) AS p05, quantile_cont(ann, 0.95) AS p95,
             avg((abs(ann) > $max_abs_annualised_basis)::INT) AS share_out FROM j GROUP BY ticker) t,
     LATERAL (SELECT * FROM (VALUES ('annualised_basis_median', med, 'INFO'), ('annualised_basis_p05', p05, 'INFO'),
        ('annualised_basis_p95', p95, 'INFO'), ('share_abs_annualised_basis_above_max', share_out, CASE WHEN share_out > 0.01 THEN 'WARN' ELSE 'INFO' END)) v(metric, value, status)) m;

-- name: futures_vs_spot
-- table: canon.fut_eod vs canon.idx_eod
SELECT ticker, m.metric, m.value, m.status, 'n=' || n
FROM (SELECT ticker, count(*) AS n, median(ann) AS med, quantile_cont(ann, 0.05) AS p05, quantile_cont(ann, 0.95) AS p95,
             avg((abs(ann) > $max_abs_annualised_basis)::INT) AS share_out
      FROM (SELECT f.ticker, (f.close / s.spot - 1) * 365.0 / f.days_to_expiry AS ann
            FROM canon.fut_eod f
            JOIN (SELECT ticker, trade_date, median(close) AS spot FROM canon.idx_eod WHERE ticker IS NOT NULL GROUP BY ticker, trade_date) s
              USING (ticker, trade_date)
            WHERE f.close > 0 AND s.spot > 0 AND f.days_to_expiry > 0)
      GROUP BY ticker) t,
     LATERAL (SELECT * FROM (VALUES ('annualised_basis_vs_spot_median', med, 'INFO'), ('annualised_basis_vs_spot_p05', p05, 'INFO'),
        ('annualised_basis_vs_spot_p95', p95, 'INFO'), ('share_abs_annualised_basis_vs_spot_above_max', share_out, CASE WHEN share_out > 0.01 THEN 'WARN' ELSE 'INFO' END)) v(metric, value, status)) m;

-- name: analytics_basis_vs_computed
-- table: canon.fut_eod
-- description: futures_analytics.basis vs (futures close - analytics underlying); a mismatch may mean a different basis definition
SELECT ticker, 'share_basis_mismatch', avg((abs(analytics_basis - (close - analytics_underlying_price)) > $basis_tolerance_points)::INT)::DOUBLE,
       CASE WHEN avg((abs(analytics_basis - (close - analytics_underlying_price)) > $basis_tolerance_points)::INT) > $basis_mismatch_warn_share THEN 'WARN' ELSE 'INFO' END,
       'n=' || count(*) || ' tolerance_points=' || $basis_tolerance_points
FROM canon.fut_eod
WHERE analytics_basis IS NOT NULL AND analytics_underlying_price IS NOT NULL AND close IS NOT NULL
GROUP BY ticker;

-- name: futures_analytics_without_market_data
-- table: stg.futures_analytics vs canon.fut_eod
SELECT a.ticker, 'rows_in_futures_analytics_not_in_fut_eod', count(*) FILTER (WHERE f.ticker IS NULL)::DOUBLE,
       CASE WHEN count(*) FILTER (WHERE f.ticker IS NULL) > 0 THEN 'WARN' ELSE 'INFO' END,
       'of ' || count(*) || ' futures_analytics rows'
FROM (SELECT upper(trim(ticker)) AS ticker, CAST(trade_date AS DATE) AS trade_date, CAST(expiry AS DATE) AS expiry FROM stg.futures_analytics) a
LEFT JOIN (SELECT DISTINCT ticker, trade_date, expiry FROM canon.fut_eod) f USING (ticker, trade_date, expiry)
GROUP BY a.ticker;
