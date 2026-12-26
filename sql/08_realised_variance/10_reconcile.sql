-- Read-only reconciliation of realised variance against the database. RV_CSV is replaced by the path of RV_observations.csv.

-- name: Q01_index_schema
SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns WHERE table_schema = 'canon' AND table_name = 'idx_eod' ORDER BY ordinal_position;

-- name: Q02_index_coverage
SELECT ticker, min(trade_date) AS first_date, max(trade_date) AS last_date, count(*) AS n_rows, count(DISTINCT trade_date) AS n_dates
FROM canon.idx_eod WHERE ticker IN ('NIFTY', 'BANKNIFTY') GROUP BY ticker ORDER BY ticker;

-- name: Q03_duplicate_index_dates
SELECT ticker, trade_date, count(*) AS n_rows, count(DISTINCT close) AS n_closes, string_agg(index_name, '; ' ORDER BY index_name) AS index_names
FROM canon.idx_eod WHERE ticker IN ('NIFTY', 'BANKNIFTY') GROUP BY ticker, trade_date HAVING count(*) > 1 ORDER BY ticker, trade_date;

-- name: Q04_missing_sessions
WITH r AS (SELECT ticker, min(trade_date) AS a, max(trade_date) AS b FROM canon.idx_eod WHERE ticker IN ('NIFTY', 'BANKNIFTY') GROUP BY ticker)
SELECT r.ticker, c.trade_date, c.session_source, c.n_idx_tickers, c.n_fut_rows
FROM r JOIN res.va_calendar c ON c.trade_date BETWEEN r.a AND r.b
WHERE NOT EXISTS (SELECT 1 FROM canon.idx_eod i WHERE i.ticker = r.ticker AND i.trade_date = c.trade_date)
ORDER BY r.ticker, c.trade_date;

-- name: Q05_nonpositive_or_null_close
SELECT ticker, trade_date, close FROM canon.idx_eod WHERE ticker IN ('NIFTY', 'BANKNIFTY') AND (close IS NULL OR close <= 0) ORDER BY ticker, trade_date;

-- name: Q06_prev_close_breaks
-- A break can mean a session missing from BOTH index and futures data (invisible to the calendar), or a restated close.
WITH x AS (
    SELECT ticker, trade_date, close, prev_close, lag(close) OVER w AS previous_row_close, lag(trade_date) OVER w AS previous_row_date
    FROM canon.idx_eod WHERE ticker IN ('NIFTY', 'BANKNIFTY') WINDOW w AS (PARTITION BY ticker ORDER BY trade_date)
)
SELECT *, prev_close / previous_row_close - 1 AS rel_diff FROM x WHERE abs(prev_close / previous_row_close - 1) > 0.0001 ORDER BY ticker, trade_date;

-- name: Q07_long_calendar_gaps
WITH x AS (SELECT trade_date, lag(trade_date) OVER (ORDER BY trade_date) AS previous_date FROM res.va_calendar)
SELECT previous_date, trade_date, date_diff('day', previous_date, trade_date) AS calendar_days FROM x WHERE date_diff('day', previous_date, trade_date) > 4 ORDER BY trade_date;

-- name: Q08_eligible_implied_counts
WITH legs AS (
    SELECT ticker, trade_date, normalised_expiry, strike,
           max(close) FILTER (WHERE option_type = 'PE') AS pc, max(volume) FILTER (WHERE option_type = 'PE') AS pv,
           max(close) FILTER (WHERE option_type = 'CE') AS cc, max(volume) FILTER (WHERE option_type = 'CE') AS cv
    FROM res.va_obs WHERE strike <= F GROUP BY ticker, trade_date, normalised_expiry, strike
    QUALIFY row_number() OVER (PARTITION BY ticker, trade_date, normalised_expiry ORDER BY strike DESC) = 1
)
SELECT p.ticker, p.maturity_role, count(*) AS n_eligible
FROM res.vp_policy_results p JOIN legs l USING (ticker, trade_date, normalised_expiry)
WHERE p.k0_policy = 'k0_two_leg' AND p.volume_threshold = 10 AND p.status = 'ok' AND p.maturity_years > 0 AND l.pc > 0 AND l.cc > 0 AND l.pv >= 1 AND l.cv >= 1
GROUP BY ALL ORDER BY ALL;

-- name: Q09_status_counts
SELECT ticker, maturity_role, implied_eligible, rv_status, status, count(*) AS n FROM read_csv('RV_CSV', header = true) GROUP BY ALL ORDER BY ALL;

-- name: Q10_horizon_completeness
WITH last AS (SELECT ticker, max(trade_date) AS last_date FROM canon.idx_eod WHERE ticker IN ('NIFTY', 'BANKNIFTY') GROUP BY ticker)
SELECT o.ticker, o.maturity_role, count(*) AS n_eligible, count(*) FILTER (WHERE o.normalised_expiry > l.last_date) AS n_expiry_after_index_data,
       count(*) FILTER (WHERE o.status = 'OK' AND o.n_observed_returns <> o.n_expected_returns) AS n_ok_with_short_horizon
FROM read_csv('RV_CSV', header = true) o JOIN last l USING (ticker) WHERE o.implied_eligible GROUP BY ALL ORDER BY ALL;

-- name: Q11_join_keys
WITH o AS (SELECT ticker, maturity_role, trade_date, normalised_expiry, implied_variance, implied_eligible FROM read_csv('RV_CSV', header = true)),
p AS (SELECT ticker, maturity_role, trade_date, normalised_expiry, variance, status, maturity_years FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' AND volume_threshold = 10)
SELECT (SELECT count(*) FROM p) AS n_pilot, (SELECT count(*) FROM o) AS n_output,
       (SELECT count(*) - count(DISTINCT (ticker, trade_date, normalised_expiry)) FROM o) AS n_duplicate_output_keys,
       (SELECT count(*) FROM p ANTI JOIN o USING (ticker, maturity_role, trade_date, normalised_expiry)) AS n_pilot_without_output,
       (SELECT count(*) FROM o ANTI JOIN p USING (ticker, maturity_role, trade_date, normalised_expiry)) AS n_output_without_pilot,
       (SELECT count(*) FROM o JOIN p USING (ticker, maturity_role, trade_date, normalised_expiry)
        WHERE o.implied_eligible AND (o.implied_variance IS NULL OR abs(o.implied_variance - p.variance) > 1e-12)) AS n_implied_variance_mismatch;

-- name: Q12_independent_realised_variance
-- Recomputes the sum of squared log returns in SQL from canon.idx_eod for every row with rv_status OK.
WITH r AS (
    SELECT ticker, trade_date, ln(close / lag(close) OVER (PARTITION BY ticker ORDER BY trade_date)) AS ret
    FROM canon.idx_eod WHERE ticker IN ('NIFTY', 'BANKNIFTY')
),
o AS (SELECT * FROM read_csv('RV_CSV', header = true) WHERE rv_status = 'OK'),
s AS (
    SELECT o.ticker, o.trade_date, o.normalised_expiry, any_value(o.realised_variance_sum) AS python_sum, any_value(o.realised_variance_annualised) AS python_annualised,
           any_value(o.n_observed_returns) AS python_n, sum(r.ret * r.ret) AS sql_sum, count(r.ret) AS sql_n
    FROM o LEFT JOIN r ON r.ticker = o.ticker AND r.trade_date > o.trade_date AND r.trade_date <= o.normalised_expiry
    GROUP BY o.ticker, o.trade_date, o.normalised_expiry
)
SELECT count(*) AS n_checked, count(*) FILTER (WHERE sql_n <> python_n) AS n_return_count_mismatch,
       count(*) FILTER (WHERE abs(sql_sum - python_sum) > 1e-12 OR sql_sum IS NULL) AS n_sum_mismatch,
       count(*) FILTER (WHERE abs(sql_sum * 365.0 / date_diff('day', trade_date, normalised_expiry) - python_annualised) > 1e-10) AS n_annualisation_mismatch
FROM s;
