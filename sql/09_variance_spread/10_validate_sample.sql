-- Independent read-only validation of the statistical sample. Every block returns (check_name, n_checked, n_violations).
-- SAMPLE, RVCSV are replaced by file paths.

-- name: S01_unique_keys
SELECT 'unique_observation_keys' AS check_name, count(*) AS n_checked, count(*) - count(DISTINCT (ticker, maturity_role, trade_date, normalised_expiry)) AS n_violations
FROM read_csv('SAMPLE', header = true);

-- name: S02_rows_match_rv_output
WITH a AS (SELECT ticker, maturity_role, trade_date, normalised_expiry, status, rv_status, implied_variance, realised_variance_annualised FROM read_csv('RVCSV', header = true)),
b AS (SELECT ticker, maturity_role, trade_date, normalised_expiry, status, rv_status, implied_variance, realised_variance_annualised FROM read_csv('SAMPLE', header = true))
SELECT 'missing_or_changed_rows_including_excluded' AS check_name, (SELECT count(*) FROM a) AS n_checked,
       (SELECT count(*) FROM (SELECT * FROM a EXCEPT ALL SELECT * FROM b)) + (SELECT count(*) FROM (SELECT * FROM b EXCEPT ALL SELECT * FROM a)) AS n_violations;

-- name: S03_implied_variance_matches_pilot
SELECT 'implied_variance_equals_pilot' AS check_name, count(*) AS n_checked, count(*) FILTER (WHERE p.variance IS NULL OR abs(s.implied_variance - p.variance) > 1e-12) AS n_violations
FROM read_csv('SAMPLE', header = true) s
LEFT JOIN res.vp_policy_results p ON p.ticker = s.ticker AND p.maturity_role = s.maturity_role AND p.trade_date = CAST(s.trade_date AS DATE)
     AND p.normalised_expiry = CAST(s.normalised_expiry AS DATE) AND p.k0_policy = 'k0_two_leg' AND p.volume_threshold = 10 AND p.status = 'ok'
WHERE s.implied_variance IS NOT NULL;

-- name: S04_spread_arithmetic
SELECT 'variance_and_volatility_spread_arithmetic' AS check_name, count(*) AS n_checked,
       count(*) FILTER (WHERE abs(variance_spread - (implied_variance - realised_variance_annualised)) > 1e-12
                           OR abs(volatility_spread - (sqrt(implied_variance) - sqrt(realised_variance_annualised))) > 1e-10) AS n_violations
FROM read_csv('SAMPLE', header = true) WHERE variance_spread IS NOT NULL;

-- name: S05_eligibility_classification
WITH legs AS (
    SELECT ticker, trade_date, normalised_expiry, strike,
           max(close) FILTER (WHERE option_type = 'PE') AS pc, max(volume) FILTER (WHERE option_type = 'PE') AS pv,
           max(close) FILTER (WHERE option_type = 'CE') AS cc, max(volume) FILTER (WHERE option_type = 'CE') AS cv
    FROM res.va_obs WHERE strike <= F GROUP BY ticker, trade_date, normalised_expiry, strike
    QUALIFY row_number() OVER (PARTITION BY ticker, trade_date, normalised_expiry ORDER BY strike DESC) = 1
),
e AS (
    SELECT p.ticker, p.maturity_role, p.trade_date, p.normalised_expiry,
           coalesce(p.status = 'ok' AND p.maturity_years > 0 AND l.pc > 0 AND l.cc > 0 AND l.pv >= 1 AND l.cv >= 1, false) AS eligible
    FROM res.vp_policy_results p LEFT JOIN legs l USING (ticker, trade_date, normalised_expiry) WHERE p.k0_policy = 'k0_two_leg' AND p.volume_threshold = 10
)
SELECT 'eligibility_classification' AS check_name, count(*) AS n_checked, count(*) FILTER (WHERE e.eligible IS DISTINCT FROM s.implied_eligible) AS n_violations
FROM read_csv('SAMPLE', header = true) s
LEFT JOIN e ON e.ticker = s.ticker AND e.maturity_role = s.maturity_role AND e.trade_date = CAST(s.trade_date AS DATE) AND e.normalised_expiry = CAST(s.normalised_expiry AS DATE);

-- name: S06_rate_scenarios_against_stored_rows
-- Only where the stored baseline-policy strip is the same strip as the candidate (equal base-rate variance).
WITH s AS (SELECT * FROM read_csv('SAMPLE', header = true) WHERE variance_spread IS NOT NULL),
j AS (
    SELECT s.*, r.rate, r.variance AS stored
    FROM s JOIN res.vp_chain_results b ON b.ticker = s.ticker AND b.maturity_role = s.maturity_role AND b.trade_date = CAST(s.trade_date AS DATE)
         AND b.normalised_expiry = CAST(s.normalised_expiry AS DATE) AND b.volume_threshold = 10 AND b.rate_scenario = 'base' AND b.status = 'ok'
         AND abs(b.variance - s.implied_variance) <= 1e-12 AND abs(b.term1 - s.term1) <= 1e-12
    JOIN res.vp_chain_results r ON r.ticker = b.ticker AND r.maturity_role = b.maturity_role AND r.trade_date = b.trade_date AND r.normalised_expiry = b.normalised_expiry
         AND r.volume_threshold = 10 AND r.rate_scenario <> 'base'
)
SELECT 'rate_scenarios_match_stored' AS check_name, count(*) AS n_checked,
       count(*) FILTER (WHERE abs((stored - realised_variance_annualised) - CASE WHEN rate < 0.06 THEN spread_r05 ELSE spread_r07 END) > 1e-10) AS n_violations
FROM j;
