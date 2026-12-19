-- name: table_coverage
-- table: canon.opt_eod / canon.fut_eod / stg.fo_volatility
SELECT ticker, 'opt_rows', count(*)::DOUBLE, 'INFO',
       'first=' || min(trade_date) || ' last=' || max(trade_date) || ' dates=' || count(DISTINCT trade_date) || ' expiries=' || count(DISTINCT expiry)
FROM canon.opt_eod GROUP BY ticker
UNION ALL
SELECT ticker, 'fut_rows', count(*)::DOUBLE, 'INFO',
       'first=' || min(trade_date) || ' last=' || max(trade_date) || ' dates=' || count(DISTINCT trade_date) || ' expiries=' || count(DISTINCT expiry)
FROM canon.fut_eod GROUP BY ticker
UNION ALL
SELECT ticker, 'fo_volatility_rows', count(*)::DOUBLE, 'INFO',
       'first=' || min(trade_date) || ' last=' || max(trade_date)
FROM stg.fo_volatility GROUP BY ticker;

-- name: rows_per_year
-- table: canon.opt_eod
SELECT ticker, 'opt_rows_' || year(trade_date), count(*)::DOUBLE, 'INFO',
       'dates=' || count(DISTINCT trade_date)
FROM canon.opt_eod GROUP BY ticker, year(trade_date);

-- name: index_mapping
-- table: canon.idx_eod
SELECT t.ticker, 'idx_rows_for_ticker', coalesce(n.n, 0)::DOUBLE,
       CASE WHEN coalesce(n.n, 0) = 0 THEN 'WARN' ELSE 'INFO' END,
       'rows in idx_eod mapped to this ticker via universe.yaml index_names (UNVERIFIED mapping)'
FROM (SELECT DISTINCT ticker FROM canon.opt_eod) t
LEFT JOIN (SELECT ticker, count(*) AS n FROM canon.idx_eod WHERE ticker IS NOT NULL GROUP BY ticker) n USING (ticker);

-- name: unmapped_index_names
-- table: canon.idx_eod
SELECT '(all)', 'n_unmapped_index_names', count(DISTINCT index_name)::DOUBLE, 'INFO',
       'examples: ' || coalesce((SELECT string_agg(index_name, ' | ') FROM (SELECT DISTINCT index_name FROM canon.idx_eod WHERE ticker IS NULL ORDER BY 1 LIMIT 25)), '')
FROM canon.idx_eod WHERE ticker IS NULL;

-- name: missing_calendar_dates
-- table: canon.opt_eod vs canon.idx_eod calendar
WITH cal AS (SELECT DISTINCT trade_date FROM canon.idx_eod),
     rng AS (SELECT ticker, min(trade_date) AS d0, max(trade_date) AS d1 FROM canon.opt_eod GROUP BY ticker),
     have AS (SELECT DISTINCT ticker, trade_date FROM canon.opt_eod),
     exp AS (SELECT r.ticker, c.trade_date FROM rng r JOIN cal c ON c.trade_date BETWEEN r.d0 AND r.d1)
SELECT e.ticker, 'share_reference_dates_missing', count(*) FILTER (WHERE h.trade_date IS NULL)::DOUBLE / count(*),
       CASE WHEN count(*) FILTER (WHERE h.trade_date IS NULL)::DOUBLE / count(*) > $max_missing_calendar_share THEN 'WARN' ELSE 'INFO' END,
       'missing=' || count(*) FILTER (WHERE h.trade_date IS NULL) || ' of ' || count(*) || ' reference dates between first and last option date'
FROM exp e LEFT JOIN have h ON h.ticker = e.ticker AND h.trade_date = e.trade_date
GROUP BY e.ticker;

-- name: chain_adequacy_sensitivity
-- table: res.chain_coverage
-- description: share of date x expiry chains with >= k eligible OTM strikes on BOTH sides, by sample, min-DTE and k
SELECT cc.ticker,
       'share_adequate scope=' || sc.scope || ' sample=' || cc.sample || ' min_dte=' || d.v || ' min_strikes=' || k.v AS metric,
       avg((cc.n_otm_calls >= k.v AND cc.n_otm_puts >= k.v)::INT)::DOUBLE AS value,
       'INFO', 'n_chains=' || count(*)
FROM res.chain_coverage cc
CROSS JOIN (SELECT unnest($min_dte_candidates) AS v) d
CROSS JOIN (SELECT unnest($min_strikes_candidates) AS v) k
CROSS JOIN (VALUES ('all'), ('monthly')) sc(scope)
WHERE cc.days_to_expiry >= d.v AND (sc.scope = 'all' OR cc.is_month_last_expiry)
GROUP BY cc.ticker, sc.scope, cc.sample, d.v, k.v;

-- name: expiry_bracket_availability
-- table: res.chain_coverage
-- description: share of trade dates with >= 2 adequate monthly expiries at/after min-DTE (proxy for a usable near/next bracket)
WITH dates AS (SELECT DISTINCT ticker, trade_date FROM canon.opt_eod),
     combos AS (SELECT s.sample, d.v AS min_dte FROM (VALUES ('price_eligible'), ('oi_qualified'), ('strict_liquidity')) s(sample)
                CROSS JOIN (SELECT unnest($min_dte_candidates) AS v) d),
     ok AS (
        SELECT cc.ticker, cc.trade_date, cb.sample, cb.min_dte, count(*) AS n
        FROM res.chain_coverage cc
        JOIN combos cb ON cb.sample = cc.sample AND cc.days_to_expiry >= cb.min_dte
        WHERE cc.is_month_last_expiry AND cc.n_otm_calls >= $min_strikes_default AND cc.n_otm_puts >= $min_strikes_default
        GROUP BY cc.ticker, cc.trade_date, cb.sample, cb.min_dte
     )
SELECT d.ticker, 'share_dates_with_bracket sample=' || c.sample || ' min_dte=' || c.min_dte || ' min_strikes=' || $min_strikes_default,
       avg((coalesce(ok.n, 0) >= 2)::INT)::DOUBLE, 'INFO', 'n_dates=' || count(*)
FROM dates d CROSS JOIN combos c
LEFT JOIN ok ON ok.ticker = d.ticker AND ok.trade_date = d.trade_date AND ok.sample = c.sample AND ok.min_dte = c.min_dte
GROUP BY d.ticker, c.sample, c.min_dte;

-- name: strike_continuity
-- table: res.chain_coverage
-- description: share of default-DTE chains (oi_qualified) whose largest OTM strike gap exceeds max_gap_steps median spacings
SELECT ticker, 'share_chains_with_strike_gap', avg((greatest(coalesce(max_gap_steps_calls, 0), coalesce(max_gap_steps_puts, 0)) > $max_gap_steps)::INT)::DOUBLE,
       'INFO', 'sample=oi_qualified min_dte=' || $min_dte_default || ' n_chains=' || count(*)
FROM res.chain_coverage
WHERE sample = 'oi_qualified' AND days_to_expiry >= $min_dte_default AND (n_otm_calls > 1 OR n_otm_puts > 1)
GROUP BY ticker;
