-- Independent reselection and recomputation. Each block returns (check_name, n_checked, n_violations).

-- name: T01_entries_and_payoffs
WITH targets(maturity_role, dte_target) AS (VALUES {{targets}}),
s AS (SELECT * FROM read_csv('SAMPLE', header = true)),
mine AS (
    SELECT s.ticker, s.maturity_role, t.dte_target, s.normalised_expiry, s.trade_date,
           CASE WHEN s.status = 'OK' THEN {{notional}} * (s.implied_variance - s.realised_variance_annualised) END AS payoff
    FROM s JOIN targets t USING (maturity_role)
    WHERE s.implied_eligible AND s.dte_calendar_days BETWEEN t.dte_target - {{window}} AND t.dte_target
    QUALIFY row_number() OVER (PARTITION BY s.ticker, s.maturity_role, t.dte_target, s.normalised_expiry ORDER BY s.trade_date) = 1
)
SELECT 'entries_and_payoffs', count(*),
       count(*) FILTER (WHERE m.trade_date IS NULL OR x.entry_date IS NULL OR m.trade_date <> x.entry_date
                           OR (m.payoff IS NULL) <> (x.payoff IS NULL) OR abs(m.payoff - x.payoff) > 1e-12)
FROM mine m FULL JOIN read_csv('TRADES', header = true) x USING (ticker, maturity_role, dte_target, normalised_expiry);

-- name: T02_summary
WITH t AS (SELECT ticker, maturity_role, dte_target, count(payoff) AS n, avg(payoff) AS m, median(payoff) AS md, sum(payoff) AS total
           FROM read_csv('TRADES', header = true) GROUP BY ALL)
SELECT 'summary_matches_trades', count(*),
       count(*) FILTER (WHERE s.n_trades IS DISTINCT FROM t.n OR abs(s.mean_payoff - t.m) > 1e-12 OR abs(s.median_payoff - t.md) > 1e-12 OR abs(s.cumulative_payoff - t.total) > 1e-10)
FROM t LEFT JOIN read_csv('SUMMARY', header = true) s USING (ticker, maturity_role, dte_target);
