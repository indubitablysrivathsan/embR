-- Independent recomputation of summaries from the sample. SAMPLE, DESC3, EXPIRY7, WEIGHT8 are replaced by file paths.

-- name: A01_descriptive_all
WITH s AS (
    SELECT ticker, maturity_role, count(*) AS n, count(DISTINCT normalised_expiry) AS ne, avg(variance_spread) AS m, median(variance_spread) AS md,
           100.0 * count(*) FILTER (WHERE variance_spread > 0) / count(*) AS pos
    FROM read_csv('SAMPLE', header = true) WHERE status = 'OK' GROUP BY ticker, maturity_role
)
SELECT 'descriptive_summary_ALL' AS check_name, count(*) AS n_checked,
       count(*) FILTER (WHERE d.n IS NULL OR s.n IS NULL OR d.n <> s.n OR d.n_expiries <> s.ne OR abs(d.mean_spread - s.m) > 1e-10 OR abs(d.median_spread - s.md) > 1e-10
                           OR abs(d.positive_pct - s.pos) > 1e-8) AS n_violations
FROM s FULL JOIN (SELECT * FROM read_csv('DESC3', header = true) WHERE dimension = 'ALL') d USING (ticker, maturity_role);

-- name: A02_expiry_rows
WITH s AS (
    SELECT ticker, maturity_role, normalised_expiry, count(*) AS n, avg(variance_spread) AS m, count(*) FILTER (WHERE variance_spread > 0) * 100.0 / count(*) AS pos
    FROM read_csv('SAMPLE', header = true) WHERE status = 'OK' GROUP BY ALL
)
SELECT 'expiry_level_rows' AS check_name, count(*) AS n_checked,
       count(*) FILTER (WHERE e.n IS NULL OR s.n IS NULL OR e.n <> s.n OR abs(e.mean_spread - s.m) > 1e-10 OR abs(e.positive_pct - s.pos) > 1e-8) AS n_violations
FROM s FULL JOIN read_csv('EXPIRY7', header = true) e USING (ticker, maturity_role, normalised_expiry);

-- name: A03_equal_expiry_mean
WITH s AS (
    SELECT ticker, maturity_role, avg(m) AS equal_mean FROM (
        SELECT ticker, maturity_role, normalised_expiry, avg(variance_spread) AS m FROM read_csv('SAMPLE', header = true) WHERE status = 'OK' GROUP BY ALL)
    GROUP BY ticker, maturity_role
)
SELECT 'equal_expiry_weighted_mean' AS check_name, count(*) AS n_checked, count(*) FILTER (WHERE w.equal_expiry_mean IS NULL OR abs(w.equal_expiry_mean - s.equal_mean) > 1e-10) AS n_violations
FROM s LEFT JOIN read_csv('WEIGHT8', header = true) w USING (ticker, maturity_role);
