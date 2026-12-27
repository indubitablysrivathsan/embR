-- Independent checks of the publication outputs. Each block returns (check_name, n_checked, n_violations). Upper-case file tokens are replaced by paths.

-- name: P01_table2
WITH s AS (SELECT ticker, maturity_role, count(*) AS n, avg(variance_spread) AS m, median(variance_spread) AS md, stddev_samp(variance_spread) AS sd
           FROM read_csv('SAMPLE', header = true) WHERE status = 'OK' GROUP BY ticker, maturity_role)
SELECT 'table2_matches_sample', count(*), count(*) FILTER (WHERE t.observations IS NULL OR s.n IS NULL OR t.observations <> s.n OR abs(t.mean_variance_spread - s.m) > 1e-10
       OR abs(t.median_variance_spread - s.md) > 1e-10 OR abs(t.std_variance_spread - s.sd) > 1e-10)
FROM s FULL JOIN read_csv('TABLE2', header = true) t USING (ticker, maturity_role);

-- name: P02_nonoverlap
WITH x AS (SELECT ticker, maturity_role, selection_policy, target_dte, trade_date,
                  lag(expiry_date) OVER (PARTITION BY ticker, maturity_role, selection_policy, target_dte ORDER BY trade_date) AS previous_expiry
           FROM read_csv('NONOVERLAP', header = true))
SELECT 'no_overlapping_return_intervals', count(*), count(*) FILTER (WHERE previous_expiry > trade_date) FROM x;

-- name: P03_waterfall
WITH s AS (SELECT ticker, maturity_role, count(*) FILTER (WHERE status = 'OK') AS ok, count(*) FILTER (WHERE status <> 'NONPOSITIVE_MATURITY') AS candidates
           FROM read_csv('SAMPLE', header = true) GROUP BY ticker, maturity_role),
w AS (SELECT ticker, maturity_role, max(remaining) FILTER (WHERE stage = 'final_sample') AS final, max(remaining + removed_at_stage) FILTER (WHERE stage_number = 1) AS start
      FROM read_csv('WATERFALL', header = true) WHERE dimension = 'ALL' GROUP BY ticker, maturity_role)
SELECT 'waterfall_start_and_end', count(*), count(*) FILTER (WHERE w.final IS DISTINCT FROM s.ok OR w.start IS DISTINCT FROM s.candidates) FROM s FULL JOIN w USING (ticker, maturity_role);
