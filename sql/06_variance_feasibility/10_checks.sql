-- Variance-strip FEASIBILITY audit checks. Read-only SELECTs over res.va_* (built by 00-02) and the source views.
-- Every block is one CSV. expiry_window: 'current' = contracts expiring at the current monthly expiry; 'next' = contracts expiring at the next monthly expiry (same observation dates).
-- DTE is NSE trading sessions (expiry day = 0). Moneyness is strike / normalised-futures-close - 1. Flags overlap; nothing is filtered, repaired or interpolated.
-- Quantile columns: p05/p25/median/p75/p95 are quantile_cont. Shares are fractions of the stated denominator column.

-- ===================================== A. Expiry, maturity and calendar =====================================

-- name: A_calendar_summary
-- description: trading-session calendar by year. weekend sessions are retained when the data has them (e.g. Budget Saturdays).
SELECT year(trade_date) AS year, count(*) AS n_sessions, count(*) FILTER (WHERE isodow >= 6) AS n_weekend_sessions,
       count(*) FILTER (WHERE session_source <> 'observed') AS n_scheduled_sessions,
       min(trade_date) AS first_session, max(trade_date) AS last_session,
       min(n_idx_tickers) FILTER (WHERE session_source = 'observed') AS min_idx_tickers_present,
       min(n_fut_rows) FILTER (WHERE session_source = 'observed') AS min_fut_rows_present
FROM res.va_calendar GROUP BY ALL ORDER BY year;

-- name: A_calendar_weekend_sessions
-- description: sessions that fall on Saturday/Sunday, for manual review against known special sessions.
SELECT trade_date, strftime(trade_date, '%A') AS weekday, session_source, n_idx_tickers, n_fut_rows
FROM res.va_calendar WHERE isodow >= 6 ORDER BY trade_date;

-- name: A_calendar_weekday_gaps
-- description: weekdays inside the calendar range that are NOT sessions (candidate holidays or data gaps). fixed_date_holiday marks the configured fixed-date holidays.
WITH bounds AS (SELECT min(trade_date) AS lo, max(trade_date) AS hi FROM res.va_calendar),
wd AS (
    SELECT CAST(d AS DATE) AS trade_date
    FROM bounds, generate_series(lo, hi, INTERVAL 1 DAY) AS t(d)
    WHERE isodow(CAST(d AS DATE)) <= 5
)
SELECT w.trade_date AS missing_weekday, strftime(w.trade_date, '%A') AS weekday, year(w.trade_date) AS year,
       strftime(w.trade_date, '%m-%d') IN (SELECT unnest(CAST($va_fixed_holiday_mmdd AS VARCHAR[]))) AS fixed_date_holiday,
       CAST(w.trade_date AS VARCHAR) IN (SELECT unnest(CAST($va_scheduled_holidays AS VARCHAR[]))) AS declared_scheduled_holiday
FROM wd w LEFT JOIN res.va_calendar c ON c.trade_date = w.trade_date
WHERE c.trade_date IS NULL ORDER BY w.trade_date;

-- name: A_calendar_gap_runs
-- description: runs of consecutive missing weekdays at least va_min_gap_run long (long runs are more likely data outages than genuine holiday clusters).
WITH bounds AS (SELECT min(trade_date) AS lo, max(trade_date) AS hi FROM res.va_calendar),
wd AS (
    SELECT CAST(d AS DATE) AS trade_date, row_number() OVER (ORDER BY d) AS wd_idx
    FROM bounds, generate_series(lo, hi, INTERVAL 1 DAY) AS t(d) WHERE isodow(CAST(d AS DATE)) <= 5
),
miss AS (
    SELECT w.trade_date, w.wd_idx, w.wd_idx - row_number() OVER (ORDER BY w.wd_idx) AS island
    FROM wd w LEFT JOIN res.va_calendar c ON c.trade_date = w.trade_date WHERE c.trade_date IS NULL
)
SELECT min(trade_date) AS run_start, max(trade_date) AS run_end, count(*) AS run_length_weekdays
FROM miss GROUP BY island HAVING count(*) >= $va_min_gap_run ORDER BY run_start;

-- name: A_calendar_known_checks
-- description: calendar validated against known dates. passed = no violations. Detail lists up to 20 offending dates.
WITH hol AS (SELECT CAST(unnest(CAST($va_known_holidays AS VARCHAR[])) AS DATE) AS d),
ses AS (SELECT CAST(unnest(CAST($va_known_sessions AS VARCHAR[])) AS DATE) AS d),
chk AS (
    SELECT 'known_holiday_is_not_a_session' AS check_name, h.d AS d FROM hol h JOIN res.va_calendar c ON c.trade_date = h.d
    UNION ALL
    SELECT 'known_session_is_in_calendar', s.d FROM ses s LEFT JOIN res.va_calendar c ON c.trade_date = s.d WHERE c.trade_date IS NULL
    UNION ALL
    SELECT 'fixed_date_weekday_holiday_is_not_a_session', trade_date FROM res.va_calendar
    WHERE isodow <= 5 AND strftime(trade_date, '%m-%d') IN (SELECT unnest(CAST($va_fixed_holiday_mmdd AS VARCHAR[])))
    UNION ALL
    SELECT 'option_expiry_is_a_session', e.d FROM (SELECT DISTINCT normalised_expiry AS d FROM res.va_obs_all) e
    LEFT JOIN res.va_calendar c ON c.trade_date = e.d WHERE c.trade_date IS NULL
    UNION ALL
    SELECT 'option_trade_date_is_a_session', t.d FROM (SELECT DISTINCT trade_date AS d FROM res.va_obs_all) t
    LEFT JOIN res.va_calendar c ON c.trade_date = t.d WHERE c.trade_date IS NULL
    UNION ALL
    SELECT 'scheduled_sessions_only_after_last_observed', c.trade_date FROM res.va_calendar c
    WHERE c.session_source <> 'observed' AND c.trade_date <= (SELECT max(trade_date) FROM res.va_calendar WHERE session_source = 'observed')
    UNION ALL
    SELECT 'declared_scheduled_holidays_are_not_sessions', c.trade_date FROM res.va_calendar c
    WHERE c.session_source <> 'observed' AND CAST(c.trade_date AS VARCHAR) IN (SELECT unnest(CAST($va_scheduled_holidays AS VARCHAR[])))
),
names AS (
    SELECT * FROM (VALUES ('known_holiday_is_not_a_session'), ('known_session_is_in_calendar'),
                          ('fixed_date_weekday_holiday_is_not_a_session'), ('option_expiry_is_a_session'),
                          ('option_trade_date_is_a_session'), ('scheduled_sessions_only_after_last_observed'),
                          ('declared_scheduled_holidays_are_not_sessions')) t(check_name)
)
SELECT n.check_name, count(c.d) AS n_violations, count(c.d) = 0 AS passed,
       array_to_string((array_agg(c.d ORDER BY c.d) FILTER (WHERE c.d IS NOT NULL))[1:20], ', ') AS detail
FROM names n LEFT JOIN chk c USING (check_name) GROUP BY n.check_name ORDER BY n.check_name;

-- name: A_source_duplicates
-- description: duplicate keys in the SOURCE views before windowing, and in the built observation table. Any non-zero value invalidates the counts below.
SELECT 'options (instrument_key, trade_date)' AS source, count(*) AS n_rows,
       count(*) - count(DISTINCT (instrument_key, trade_date)) AS n_duplicate_rows
FROM {{va_opt_view_all}} WHERE list_contains($tickers, ticker)
UNION ALL
SELECT 'futures (ticker, trade_date, normalised_expiry)', count(*),
       count(*) - count(DISTINCT (ticker, trade_date, normalised_expiry))
FROM {{va_fut_view}} WHERE list_contains($tickers, ticker)
UNION ALL
SELECT 'monthly_expiry_windows (ticker, current_expiry)', count(*),
       count(*) - count(DISTINCT (ticker, current_expiry))
FROM {{va_windows_view}} WHERE list_contains($tickers, ticker)
UNION ALL
SELECT 'va_obs_all (instrument_key, trade_date)', count(*), count(*) - count(DISTINCT (instrument_key, trade_date))
FROM res.va_obs_all
UNION ALL
SELECT 'va_obs (selected; instrument_key, trade_date)', count(*), count(*) - count(DISTINCT (instrument_key, trade_date))
FROM res.va_obs
ORDER BY 1;

-- name: A_window_summary
SELECT o.ticker, o.win AS expiry_window, count(*) AS n_obs, count(DISTINCT o.trade_date) AS n_trade_dates,
       count(DISTINCT o.normalised_expiry) AS n_expiries, count(DISTINCT o.instrument_key) AS n_contracts,
       (SELECT count(*) FROM res.va_chain c WHERE c.ticker = o.ticker AND c.win = o.win) AS n_chains,
       min(o.trade_date) AS first_trade_date, max(o.trade_date) AS last_trade_date,
       min(o.normalised_expiry) AS first_expiry, max(o.normalised_expiry) AS last_expiry
FROM res.va_obs o GROUP BY o.ticker, o.win ORDER BY 1, 2;

-- name: A_dte_distribution
-- description: trading-session DTE over chains (one row per chain, not per contract).
SELECT ticker, win AS expiry_window, count(*) AS n_chains, count(*) FILTER (WHERE dte_sessions IS NULL) AS n_dte_null,
       min(dte_sessions) AS dte_min, quantile_cont(dte_sessions, 0.05) AS dte_p05, quantile_cont(dte_sessions, 0.25) AS dte_p25,
       median(dte_sessions) AS dte_median, quantile_cont(dte_sessions, 0.75) AS dte_p75, quantile_cont(dte_sessions, 0.95) AS dte_p95,
       max(dte_sessions) AS dte_max
FROM res.va_chain GROUP BY ALL ORDER BY 1, 2;

-- name: A_dte_validation
-- description: trading-session DTE integrity. Convention: expiry session included, trade date excluded, expiry day = 0. check_type 'hard' must have zero violations; 'diagnostic' rows are evidence only and never fail a run (a low sessions-per-calendar-day ratio can be legitimate, e.g. observed data gaps or long holiday runs).
WITH pairs AS (
    SELECT DISTINCT trade_date, normalised_expiry, dte_sessions, dte_calendar_days FROM res.va_obs
),
rc AS (
    SELECT p.*, (SELECT count(*) FROM res.va_calendar c WHERE c.trade_date > p.trade_date AND c.trade_date <= p.normalised_expiry) AS dte_direct
    FROM pairs p
)
SELECT 'dte_is_not_null' AS check_name, 'hard' AS check_type, count(*) AS n_checked, count(*) FILTER (WHERE dte_sessions IS NULL) AS n_violations FROM rc
UNION ALL SELECT 'dte_is_non_negative', 'hard', count(*) FILTER (WHERE dte_sessions IS NOT NULL), count(*) FILTER (WHERE dte_sessions < 0) FROM rc
UNION ALL SELECT 'expiry_day_dte_is_zero', 'hard', count(*) FILTER (WHERE trade_date = normalised_expiry),
       count(*) FILTER (WHERE trade_date = normalised_expiry AND dte_sessions IS DISTINCT FROM 0) FROM rc
UNION ALL SELECT 'matches_direct_session_count', 'hard', count(*) FILTER (WHERE dte_sessions IS NOT NULL),
       count(*) FILTER (WHERE dte_sessions IS NOT NULL AND dte_sessions <> dte_direct) FROM rc
UNION ALL SELECT 'sessions_not_more_than_calendar_days', 'hard', count(*) FILTER (WHERE dte_sessions IS NOT NULL),
       count(*) FILTER (WHERE dte_sessions > dte_calendar_days) FROM rc
UNION ALL SELECT 'sessions_per_calendar_day_above_0.4', 'diagnostic', count(*) FILTER (WHERE dte_sessions >= 1),
       count(*) FILTER (WHERE dte_sessions >= 1 AND dte_sessions < 0.4 * dte_calendar_days) FROM rc
ORDER BY 2, 1;

-- name: A_expiry_matching
-- description: share of option observations with a same-ticker, same-date, same-normalised-expiry futures close.
SELECT ticker, win AS expiry_window, dte_bucket, count(*) AS n_obs, count(*) FILTER (WHERE F IS NOT NULL) AS n_with_forward,
       round(count(*) FILTER (WHERE F IS NOT NULL) * 1.0 / count(*), 6) AS forward_match_share,
       count(DISTINCT (trade_date, normalised_expiry)) AS n_chains,
       count(DISTINCT (trade_date, normalised_expiry)) FILTER (WHERE F IS NULL) AS n_chains_without_forward
FROM res.va_obs GROUP BY ALL ORDER BY ticker, expiry_window, min(dte_sessions);

-- name: A_forward_match_exceptions
-- description: expiries for which at least one option observation has no matched futures close.
SELECT ticker, win AS expiry_window, normalised_expiry, count(*) AS n_obs, count(*) FILTER (WHERE F IS NULL) AS n_without_forward,
       count(DISTINCT trade_date) FILTER (WHERE F IS NULL) AS n_trade_dates_without_forward
FROM res.va_obs GROUP BY ALL HAVING count(*) FILTER (WHERE F IS NULL) > 0 ORDER BY ticker, expiry_window, normalised_expiry;

-- name: A_missing_expiry_observations
-- description: per expiry, sessions inside the observation window (from the calendar) versus distinct trade dates that have option rows.
WITH per AS (
    SELECT ticker, win, normalised_expiry, any_value(window_start_expiry) AS ws, any_value(window_end_expiry) AS we,
           count(DISTINCT trade_date) AS n_dates_observed
    FROM res.va_obs GROUP BY ALL
)
SELECT p.ticker, p.win AS expiry_window, p.normalised_expiry, p.ws AS window_start_exclusive, p.we AS window_end_inclusive,
       (SELECT count(*) FROM res.va_calendar c WHERE c.trade_date > p.ws AND c.trade_date <= p.we) AS n_sessions_in_window,
       p.n_dates_observed,
       (SELECT count(*) FROM res.va_calendar c WHERE c.trade_date > p.ws AND c.trade_date <= p.we) - p.n_dates_observed AS n_sessions_without_options
FROM per p
WHERE (SELECT count(*) FROM res.va_calendar c WHERE c.trade_date > p.ws AND c.trade_date <= p.we) <> p.n_dates_observed
ORDER BY p.ticker, expiry_window, p.normalised_expiry;


-- ===================================== A'. Maturity pair, scheduled sessions and selection =====================================

-- name: A_calendar_scheduled_sessions
-- description: sessions that are NOT observed in the data but declared in config/variance_audit.yaml (after the last observed trade date). The assumption set behind every DTE that reaches into them.
SELECT c.trade_date, strftime(c.trade_date, '%A') AS weekday, c.session_source, c.session_idx,
       (SELECT max(trade_date) FROM res.va_calendar WHERE session_source = 'observed') AS last_observed_session
FROM res.va_calendar c WHERE c.session_source <> 'observed' ORDER BY c.trade_date;

-- name: A_scheduled_session_dependence
-- description: selected observations whose trading-session DTE counts at least one scheduled (not observed) session, and how many would shift by one if scheduled special sessions (e.g. Diwali Muhurat) were not counted.
WITH pr AS (SELECT DISTINCT trade_date, normalised_expiry FROM res.va_obs),
dep AS (
    SELECT p.trade_date, p.normalised_expiry,
           (SELECT count(*) FROM res.va_calendar c WHERE c.session_source <> 'observed' AND c.trade_date > p.trade_date AND c.trade_date <= p.normalised_expiry) AS n_scheduled,
           (SELECT count(*) FROM res.va_calendar c WHERE c.session_source = 'scheduled_special' AND c.trade_date > p.trade_date AND c.trade_date <= p.normalised_expiry) AS n_special
    FROM pr p
)
SELECT o.ticker, o.win AS expiry_window, o.normalised_expiry, count(*) AS n_obs,
       count(*) FILTER (WHERE d.n_scheduled > 0) AS n_dte_uses_scheduled_sessions,
       count(*) FILTER (WHERE d.n_special > 0) AS n_dte_uses_special_session,
       min(o.trade_date) FILTER (WHERE d.n_scheduled > 0) AS first_trade_date_affected, max(d.n_scheduled) AS max_scheduled_sessions_counted
FROM res.va_obs o JOIN dep d ON d.trade_date = o.trade_date AND d.normalised_expiry = o.normalised_expiry
GROUP BY ALL HAVING count(*) FILTER (WHERE d.n_scheduled > 0) > 0 ORDER BY ticker, expiry_window, o.normalised_expiry;

-- name: A_selection_summary
-- description: accounting of every candidate observation (both windows, whole history) against the selected maturity pair. selected = enters va_obs. With no pair configured everything is selected.
SELECT ticker, win AS expiry_window, selected, exclusion_reason, pair_phase, count(*) AS n_obs,
       count(DISTINCT normalised_expiry) AS n_expiries, count(DISTINCT trade_date) AS n_trade_dates,
       min(trade_date) AS first_trade_date, max(trade_date) AS last_trade_date,
       count(*) FILTER (WHERE dte_sessions IS NULL) AS n_dte_null
FROM res.va_obs_all GROUP BY ALL ORDER BY ticker, expiry_window, selected DESC, exclusion_reason, pair_phase;

-- name: A_selection_detail_near_pair
-- description: per ticker, window and expiry within 70 days of the selected pair (both sides), including contracts maturing after the next expiry (e.g. December) and their exclusion reason and DTE status.
WITH p AS (SELECT CAST($va_pair_current_expiry AS DATE) AS c, CAST($va_pair_next_expiry AS DATE) AS n)
SELECT o.ticker, o.win AS expiry_window, o.normalised_expiry, o.selected, o.exclusion_reason, o.pair_phase, count(*) AS n_obs,
       count(DISTINCT o.trade_date) AS n_trade_dates, min(o.trade_date) AS first_trade_date, max(o.trade_date) AS last_trade_date,
       count(*) FILTER (WHERE o.dte_sessions IS NULL) AS n_dte_null, min(o.dte_sessions) AS dte_min, max(o.dte_sessions) AS dte_max
FROM res.va_obs_all o, p
WHERE p.c IS NOT NULL AND o.normalised_expiry BETWEEN p.c - 70 AND p.n + 70
GROUP BY ALL ORDER BY o.ticker, expiry_window, o.normalised_expiry, o.selected DESC;

-- name: A_pair_expiry_verification
-- description: evidence for the configured pair against the normalisation objects. (1) option rows whose raw OR normalised expiry lies within 5 days of either pair date, (2) monthly_expiry_windows rows in range, (3) expiry_date_map rows in range. Compare raw vs normalised expiry here.
WITH p AS (SELECT CAST($va_pair_current_expiry AS DATE) AS c, CAST($va_pair_next_expiry AS DATE) AS n)
SELECT 'options' AS source, o.ticker, CAST(o.expiry AS VARCHAR) AS raw_expiry, CAST(o.normalised_expiry AS VARCHAR) AS normalised_expiry,
       CAST(NULL AS VARCHAR) AS previous_expiry, count(*) AS n_rows, min(o.trade_date) AS first_trade_date, max(o.trade_date) AS last_trade_date
FROM {{va_opt_view_all}} o, p
WHERE p.c IS NOT NULL AND list_contains($tickers, o.ticker)
  AND (o.expiry BETWEEN p.c - 5 AND p.c + 5 OR o.normalised_expiry BETWEEN p.c - 5 AND p.c + 5
       OR o.expiry BETWEEN p.n - 5 AND p.n + 5 OR o.normalised_expiry BETWEEN p.n - 5 AND p.n + 5)
GROUP BY ALL
UNION ALL
SELECT 'monthly_expiry_windows', w.ticker, NULL, CAST(w.current_expiry AS VARCHAR), CAST(w.previous_expiry AS VARCHAR), 1, NULL, NULL
FROM {{va_windows_view}} w, p
WHERE p.c IS NOT NULL AND list_contains($tickers, w.ticker) AND w.current_expiry BETWEEN p.c - 40 AND p.n + 45
UNION ALL
SELECT 'expiry_date_map', m.ticker, CAST(m.raw_expiry AS VARCHAR), CAST(m.normalised_expiry AS VARCHAR), NULL, 1, NULL, NULL
FROM {{va_expiry_map_view}} m, p
WHERE p.c IS NOT NULL AND list_contains($tickers, m.ticker) AND m.raw_expiry BETWEEN p.c - 40 AND p.n + 45
ORDER BY 1, 2, 4, 3;

-- name: A_pair_validation
-- description: explicit validation of the selected maturity pair. passed = no violations. With no pair configured a single informational row is returned. A failed row makes the runner abort after the CSVs are written.
WITH p AS (SELECT CAST($va_pair_current_expiry AS DATE) AS c, CAST($va_pair_next_expiry AS DATE) AS n),
tk AS (SELECT unnest(CAST($tickers AS VARCHAR[])) AS t),
ph AS (SELECT * FROM (VALUES ('pair_current_maturity'), ('pair_next_maturity_during_current_cycle'), ('pair_next_maturity_own_cycle')) x(pair_phase)),
chk AS (
    SELECT 'pair_mode_disabled_all_history' AS check_name, 1 AS n_checked, 0 AS n_violations, 'no pair configured: every cycle is audited' AS detail
    FROM p WHERE c IS NULL
    UNION ALL
    SELECT 'current_expiry_has_calendar_index', 1, (SELECT count(*) FROM p WHERE c NOT IN (SELECT trade_date FROM res.va_calendar)),
           (SELECT 'session_idx=' || coalesce(CAST(max(cal.session_idx) AS VARCHAR), 'NONE') || ' source=' || coalesce(max(cal.session_source), 'NONE')
            FROM p LEFT JOIN res.va_calendar cal ON cal.trade_date = p.c) FROM p WHERE c IS NOT NULL
    UNION ALL
    SELECT 'next_expiry_has_calendar_index', 1, (SELECT count(*) FROM p WHERE n NOT IN (SELECT trade_date FROM res.va_calendar)),
           (SELECT 'session_idx=' || coalesce(CAST(max(cal.session_idx) AS VARCHAR), 'NONE') || ' source=' || coalesce(max(cal.session_source), 'NONE')
            FROM p LEFT JOIN res.va_calendar cal ON cal.trade_date = p.n) FROM p WHERE c IS NOT NULL
    UNION ALL
    SELECT 'next_expiry_follows_current_in_monthly_windows', (SELECT count(*) FROM tk),
           (SELECT count(*) FROM tk WHERE NOT EXISTS (SELECT 1 FROM {{va_windows_view}} w, p WHERE w.ticker = tk.t AND w.current_expiry = p.n AND w.previous_expiry = p.c)),
           'each ticker needs a monthly_expiry_windows row with current_expiry = next and previous_expiry = current' FROM p WHERE c IS NOT NULL
    UNION ALL
    SELECT 'every_ticker_has_observations_in_each_pair_phase', (SELECT count(*) FROM tk) * 3,
           (SELECT count(*) FROM tk CROSS JOIN ph WHERE NOT EXISTS (SELECT 1 FROM res.va_obs o WHERE o.ticker = tk.t AND o.pair_phase = ph.pair_phase)),
           'phases: current maturity; next maturity on the current-cycle dates; next maturity on its own (November) dates' FROM p WHERE c IS NOT NULL
    UNION ALL
    SELECT 'dte_non_null_for_every_selected_observation', count(*), count(*) FILTER (WHERE dte_sessions IS NULL), 'selected observations' FROM res.va_obs, p WHERE p.c IS NOT NULL
    UNION ALL
    SELECT 'no_contract_outside_selected_pair', count(*), count(*) FILTER (WHERE normalised_expiry NOT IN (p.c, p.n)),
           'selected contracts must expire on the current or next pair date only' FROM res.va_obs, p WHERE p.c IS NOT NULL
    UNION ALL
    SELECT 'no_contract_expiring_after_next_expiry_selected', count(*), count(*) FILTER (WHERE normalised_expiry > p.n),
           (SELECT 'excluded contracts after next expiry: ' || coalesce(string_agg(DISTINCT CAST(a.normalised_expiry AS VARCHAR), ', ' ORDER BY CAST(a.normalised_expiry AS VARCHAR)), 'none')
            FROM res.va_obs_all a WHERE a.normalised_expiry > p.n AND NOT a.selected) FROM res.va_obs, p WHERE p.c IS NOT NULL GROUP BY p.n, p.c
    UNION ALL
    SELECT 'window_assignment_consistent', count(*),
           count(*) FILTER (WHERE NOT (trade_date > window_start_expiry AND trade_date <= window_end_expiry)
                                 OR (win = 'current' AND window_end_expiry <> normalised_expiry)
                                 OR (win = 'next' AND NOT (window_end_expiry = near_expiry AND near_expiry = p.c AND normalised_expiry = p.n))
                                 OR (win = 'current' AND normalised_expiry = p.n AND NOT (window_start_expiry = p.c))),
           'current rows lie in (previous expiry, expiry]; next-maturity rows in the current cycle lie in (previous expiry of C, C]; November rows lie in (C, N]'
    FROM res.va_obs, p WHERE p.c IS NOT NULL
)
SELECT check_name, n_checked, n_violations, n_violations = 0 AS passed, detail FROM chk
WHERE check_name = 'pair_mode_disabled_all_history' OR (SELECT c FROM p) IS NOT NULL  -- aggregate checks emit a row even over nothing
ORDER BY check_name;

-- ===================================== B. Strike and moneyness coverage =====================================

-- name: B_chain_strike_counts
SELECT ticker, win AS expiry_window, dte_bucket, count(*) AS n_chains,
       min(n_strikes) AS strikes_min, quantile_cont(n_strikes, 0.05) AS strikes_p05, quantile_cont(n_strikes, 0.25) AS strikes_p25,
       median(n_strikes) AS strikes_median, quantile_cont(n_strikes, 0.75) AS strikes_p75, quantile_cont(n_strikes, 0.95) AS strikes_p95,
       max(n_strikes) AS strikes_max, median(n_contracts) AS contracts_median
FROM res.va_chain GROUP BY ALL ORDER BY ticker, expiry_window, min(dte_sessions);

-- name: B_strike_spacing
-- description: distribution of gaps between consecutive listed strikes within a chain, by the moneyness band of the lower strike. share_of_band is a share of that band's intervals.
WITH s AS (SELECT DISTINCT ticker, win, trade_date, normalised_expiry, strike, F FROM res.va_obs WHERE F > 0),
d AS (
    SELECT ticker, win, F, strike - lag(strike) OVER w AS spacing, lag(strike) OVER w AS lower_strike
    FROM s WINDOW w AS (PARTITION BY ticker, win, trade_date, normalised_expiry ORDER BY strike)
),
b AS (
    SELECT ticker, win, round(spacing, 6) AS spacing,
           CASE WHEN abs(lower_strike / F - 1) <= 0.01 THEN '0-1%' WHEN abs(lower_strike / F - 1) <= 0.02 THEN '1-2%'
                WHEN abs(lower_strike / F - 1) <= 0.05 THEN '2-5%' WHEN abs(lower_strike / F - 1) <= 0.10 THEN '5-10%'
                WHEN abs(lower_strike / F - 1) <= 0.20 THEN '10-20%' ELSE '20%+' END AS m_band
    FROM d WHERE spacing IS NOT NULL
)
SELECT *, round(n_intervals * 1.0 / sum(n_intervals) OVER (PARTITION BY ticker, expiry_window, m_band), 6) AS share_of_band
FROM (SELECT ticker, win AS expiry_window, m_band, spacing, count(*) AS n_intervals FROM b GROUP BY ALL)
ORDER BY ticker, expiry_window, m_band, spacing;

-- name: B_forward_moneyness_coverage
-- description: lowest/highest listed strike relative to the forward (any option type, any price), by DTE bucket.
SELECT ticker, win AS expiry_window, dte_bucket, count(*) AS n_chains,
       quantile_cont(min_strike / F - 1, 0.05) AS lowest_strike_moneyness_p05, median(min_strike / F - 1) AS lowest_strike_moneyness_median,
       quantile_cont(min_strike / F - 1, 0.95) AS lowest_strike_moneyness_p95,
       quantile_cont(max_strike / F - 1, 0.05) AS highest_strike_moneyness_p05, median(max_strike / F - 1) AS highest_strike_moneyness_median,
       quantile_cont(max_strike / F - 1, 0.95) AS highest_strike_moneyness_p95,
       count(*) FILTER (WHERE min_strike < F AND max_strike > F) AS n_chains_listing_both_sides,
       round(count(*) FILTER (WHERE min_strike < F AND max_strike > F) * 1.0 / count(*), 6) AS share_listing_both_sides
FROM res.va_chain WHERE has_forward AND F > 0 GROUP BY ALL ORDER BY ticker, expiry_window, min(dte_sessions);

-- ===================================== C. Option availability =====================================

-- name: C_otm_availability
-- description: OTM strike counts per chain (listed = any row; priced = close > 0), relative to the normalised futures forward. Chains missing a whole side are counted.
SELECT ticker, win AS expiry_window, dte_bucket, count(*) AS n_chains,
       median(n_otm_put_strikes) AS otm_put_listed_median, median(n_otm_call_strikes) AS otm_call_listed_median,
       median(n_otm_put_priced) AS otm_put_priced_median, median(n_otm_call_priced) AS otm_call_priced_median,
       quantile_cont(n_otm_put_priced, 0.05) AS otm_put_priced_p05, quantile_cont(n_otm_call_priced, 0.05) AS otm_call_priced_p05,
       count(*) FILTER (WHERE n_otm_put_priced = 0) AS n_chains_no_priced_otm_put,
       count(*) FILTER (WHERE n_otm_call_priced = 0) AS n_chains_no_priced_otm_call,
       count(*) FILTER (WHERE n_otm_put_priced = 0 OR n_otm_call_priced = 0) AS n_chains_missing_a_side
FROM res.va_chain WHERE has_forward GROUP BY ALL ORDER BY ticker, expiry_window, min(dte_sessions);

-- name: C_call_put_slots
-- description: per (chain, strike) slot: which of call/put exist and are priced, aggregated by moneyness band of the strike and DTE bucket.
WITH slot AS (
    SELECT ticker, win, trade_date, normalised_expiry, strike, any_value(m_band) AS m_band, any_value(dte_bucket) AS dte_bucket,
           bool_or(option_type = $call_code) AS has_call, bool_or(option_type = $put_code) AS has_put,
           bool_or(option_type = $call_code AND is_priced) AS call_priced, bool_or(option_type = $put_code AND is_priced) AS put_priced
    FROM res.va_obs WHERE F IS NOT NULL GROUP BY ticker, win, trade_date, normalised_expiry, strike
)
SELECT ticker, win AS expiry_window, m_band, dte_bucket, count(*) AS n_strike_slots,
       count(*) FILTER (WHERE has_call AND has_put) AS n_both_listed, count(*) FILTER (WHERE has_call AND NOT has_put) AS n_call_only_listed,
       count(*) FILTER (WHERE has_put AND NOT has_call) AS n_put_only_listed,
       count(*) FILTER (WHERE call_priced AND put_priced) AS n_both_priced, count(*) FILTER (WHERE call_priced AND NOT put_priced) AS n_call_priced_only,
       count(*) FILTER (WHERE put_priced AND NOT call_priced) AS n_put_priced_only, count(*) FILTER (WHERE NOT call_priced AND NOT put_priced) AS n_neither_priced
FROM slot GROUP BY ALL ORDER BY ticker, expiry_window, m_band, dte_bucket;

-- name: C_missing_strikes
-- description: a strike is 'missing' on a date when it is listed for the same expiry on other dates inside that chain's observed strike range but has no row for the date. Data-driven (no assumed strike grid). missing_call/put = strike present with only the other type.
WITH rng AS (SELECT ticker, win, trade_date, normalised_expiry, min(strike) AS lo, max(strike) AS hi FROM res.va_obs GROUP BY ALL),
univ AS (SELECT DISTINCT ticker, win, normalised_expiry, strike FROM res.va_obs),
slot AS (
    SELECT r.ticker, r.win, r.trade_date, r.normalised_expiry, u.strike,
           bool_or(o.option_type = $call_code) AS has_call, bool_or(o.option_type = $put_code) AS has_put, count(o.obs_id) AS n_rows
    FROM rng r
    JOIN univ u ON u.ticker = r.ticker AND u.win = r.win AND u.normalised_expiry = r.normalised_expiry AND u.strike BETWEEN r.lo AND r.hi
    LEFT JOIN res.va_obs o ON o.ticker = r.ticker AND o.win = r.win AND o.trade_date = r.trade_date
                          AND o.normalised_expiry = r.normalised_expiry AND o.strike = u.strike
    GROUP BY r.ticker, r.win, r.trade_date, r.normalised_expiry, u.strike
),
per AS (
    SELECT ticker, win, trade_date, normalised_expiry, count(*) AS n_expected_strikes,
           count(*) FILTER (WHERE n_rows = 0) AS n_missing_strikes,
           count(*) FILTER (WHERE n_rows > 0 AND NOT coalesce(has_call, FALSE)) AS n_missing_call,
           count(*) FILTER (WHERE n_rows > 0 AND NOT coalesce(has_put, FALSE)) AS n_missing_put
    FROM slot GROUP BY ALL
)
SELECT p.ticker, p.win AS expiry_window, c.dte_bucket, count(*) AS n_chains, sum(p.n_expected_strikes) AS n_expected_strike_slots,
       sum(p.n_missing_strikes) AS n_missing_strikes, sum(p.n_missing_call) AS n_missing_call, sum(p.n_missing_put) AS n_missing_put,
       round(sum(p.n_missing_strikes) * 1.0 / sum(p.n_expected_strikes), 6) AS missing_strike_share,
       count(*) FILTER (WHERE p.n_missing_strikes > 0) AS n_chains_with_missing_strikes,
       median(p.n_missing_strikes) AS missing_per_chain_median, quantile_cont(p.n_missing_strikes, 0.95) AS missing_per_chain_p95,
       max(p.n_missing_strikes) AS missing_per_chain_max
FROM per p JOIN res.va_chain c ON c.ticker = p.ticker AND c.win = p.win AND c.trade_date = p.trade_date AND c.normalised_expiry = p.normalised_expiry
GROUP BY ALL ORDER BY p.ticker, expiry_window, min(c.dte_sessions);

-- ===================================== D. Liquidity and price quality =====================================

-- name: D_volume_distribution
-- description: volume by moneyness band and DTE bucket. volume NULL is counted separately and treated as 0 in shares.
SELECT ticker, win AS expiry_window, dte_bucket, m_band, count(*) AS n_obs, count(*) FILTER (WHERE volume IS NULL) AS n_volume_null,
       count(*) FILTER (WHERE is_priced) AS n_priced, count(*) FILTER (WHERE is_priced AND coalesce(volume, 0) = 0) AS n_priced_zero_volume,
       round(count(*) FILTER (WHERE is_priced AND coalesce(volume, 0) = 0) * 1.0 / nullif(count(*) FILTER (WHERE is_priced), 0), 6) AS priced_zero_volume_share,
       quantile_cont(volume, 0.25) FILTER (WHERE is_priced) AS volume_p25, median(volume) FILTER (WHERE is_priced) AS volume_median,
       quantile_cont(volume, 0.75) FILTER (WHERE is_priced) AS volume_p75, quantile_cont(volume, 0.90) FILTER (WHERE is_priced) AS volume_p90,
       quantile_cont(volume, 0.99) FILTER (WHERE is_priced) AS volume_p99, max(volume) FILTER (WHERE is_priced) AS volume_max
FROM res.va_obs GROUP BY ALL ORDER BY ticker, expiry_window, min(dte_sessions), min(abs(moneyness));

-- name: D_price_validity
-- description: confirmed invalid premiums (NULL or <= 0 close) versus priced rows, and priced rows below each volume threshold (sensitivity, not a recommendation).
WITH thr AS (SELECT unnest(CAST($va_volume_thresholds AS INTEGER[])) AS min_volume)
SELECT o.ticker, o.win AS expiry_window, o.m_band, t.min_volume AS volume_threshold, count(*) AS n_obs,
       count(*) FILTER (WHERE o.close IS NULL) AS n_close_null, count(*) FILTER (WHERE o.close <= 0) AS n_close_non_positive,
       count(*) FILTER (WHERE o.is_priced) AS n_priced,
       count(*) FILTER (WHERE o.is_priced AND coalesce(o.volume, 0) < t.min_volume) AS n_priced_below_threshold,
       round(count(*) FILTER (WHERE o.is_priced AND coalesce(o.volume, 0) < t.min_volume) * 1.0 / nullif(count(*) FILTER (WHERE o.is_priced), 0), 6) AS share_of_priced_below_threshold
FROM res.va_obs o CROSS JOIN thr t GROUP BY ALL ORDER BY ticker, expiry_window, m_band, volume_threshold;

-- name: D_stale_evidence
-- description: evidence only, no stale label. 'unchanged' = close equals the previous SESSION's close for the same contract. Unchanged with volume 0 is carry-forward-like; unchanged with volume > 0 can be a genuine unchanged trade. close vs last/settlement differences are diagnostics.
SELECT ticker, win AS expiry_window, m_band, count(*) AS n_obs,
       count(*) FILTER (WHERE is_priced AND prev_gap_sessions = 1 AND prev_close > 0) AS n_priced_with_prev_session,
       count(*) FILTER (WHERE is_priced AND prev_gap_sessions = 1 AND prev_close > 0 AND close = prev_close) AS n_unchanged_close,
       count(*) FILTER (WHERE is_priced AND prev_gap_sessions = 1 AND prev_close > 0 AND close = prev_close AND coalesce(volume, 0) = 0) AS n_unchanged_zero_volume,
       count(*) FILTER (WHERE is_priced AND prev_gap_sessions = 1 AND prev_close > 0 AND close = prev_close AND coalesce(volume, 0) > 0) AS n_unchanged_with_volume,
       round(count(*) FILTER (WHERE is_priced AND prev_gap_sessions = 1 AND prev_close > 0 AND close = prev_close) * 1.0
             / nullif(count(*) FILTER (WHERE is_priced AND prev_gap_sessions = 1 AND prev_close > 0), 0), 6) AS unchanged_share,
       count(*) FILTER (WHERE is_priced AND last IS NULL) AS n_last_null, count(*) FILTER (WHERE is_priced AND last IS NOT NULL AND last <> close) AS n_close_ne_last,
       count(*) FILTER (WHERE is_priced AND settlement_price IS NULL) AS n_settlement_null,
       count(*) FILTER (WHERE is_priced AND settlement_price IS NOT NULL AND settlement_price <> close) AS n_close_ne_settlement
FROM res.va_obs GROUP BY ALL ORDER BY ticker, expiry_window, m_band;

-- ===================================== E. Theoretical bounds =====================================
-- Black-76 style bounds on the premium with forward F and discount df = exp(-rate * dte_sessions / va_sessions_per_year):
--   call lower df*max(F-K,0), upper df*F;  put lower df*max(K-F,0), upper df*K.   Checked on priced rows with a forward and a defined DTE.

-- name: E_bounds_summary
-- description: bound checks per rate scenario. n_obs_all counts every observation in the group; n_checked is priced with forward and DTE.
WITH rt AS (SELECT unnest(CAST($va_rates AS DOUBLE[])) AS rate),
tot AS (SELECT ticker, win, dte_bucket, m_band, count(*) AS n_obs_all FROM res.va_obs GROUP BY ALL),
b AS (
    SELECT o.ticker, o.win, o.dte_bucket, o.dte_sessions, o.m_band, r.rate, o.option_type, o.close, o.F, o.strike,
           exp(-r.rate * o.dte_sessions / $va_sessions_per_year) AS df
    FROM res.va_obs o CROSS JOIN rt r WHERE o.is_priced AND o.F > 0 AND o.dte_sessions IS NOT NULL
),
v AS (
    SELECT *, df * CASE WHEN option_type = $call_code THEN greatest(F - strike, 0) ELSE greatest(strike - F, 0) END AS lower_b,
              df * CASE WHEN option_type = $call_code THEN F ELSE strike END AS upper_b
    FROM b
)
SELECT v.rate, v.ticker, v.win AS expiry_window, v.dte_bucket, v.m_band, any_value(t.n_obs_all) AS n_obs_all, count(*) AS n_checked,
       count(*) FILTER (WHERE close < lower_b - $va_price_tol) AS n_lower_violations,
       count(*) FILTER (WHERE close > upper_b + $va_price_tol) AS n_upper_violations,
       count(*) FILTER (WHERE close >= lower_b - $va_price_tol AND close <= upper_b + $va_price_tol) AS n_valid,
       round(count(*) FILTER (WHERE close < lower_b - $va_price_tol) * 1.0 / count(*), 8) AS lower_violation_share,
       round(count(*) FILTER (WHERE close > upper_b + $va_price_tol) * 1.0 / count(*), 8) AS upper_violation_share
FROM v JOIN tot t ON t.ticker = v.ticker AND t.win = v.win AND t.dte_bucket = v.dte_bucket AND t.m_band = v.m_band
GROUP BY v.rate, v.ticker, v.win, v.dte_bucket, v.m_band ORDER BY v.rate, v.ticker, expiry_window, min(v.dte_sessions), v.m_band;

-- name: E_bounds_magnitude
-- description: size of bound violations at the base rate, in index points and in ticks. volume_class separates violations that carry volume from those that do not.
WITH b AS (
    SELECT o.*, exp(-$va_rate_base * o.dte_sessions / $va_sessions_per_year) AS df
    FROM res.va_obs o WHERE o.is_priced AND o.F > 0 AND o.dte_sessions IS NOT NULL
),
v AS (
    SELECT *, df * CASE WHEN option_type = $call_code THEN greatest(F - strike, 0) ELSE greatest(strike - F, 0) END AS lower_b,
              df * CASE WHEN option_type = $call_code THEN F ELSE strike END AS upper_b FROM b
),
x AS (
    SELECT ticker, win, m_band, CASE WHEN coalesce(volume, 0) > 0 THEN 'volume>0' ELSE 'volume=0' END AS volume_class,
           CASE WHEN close < lower_b - $va_price_tol THEN 'lower' ELSE 'upper' END AS violation_type,
           CASE WHEN close < lower_b - $va_price_tol THEN lower_b - close ELSE close - upper_b END AS magnitude_points
    FROM v WHERE close < lower_b - $va_price_tol OR close > upper_b + $va_price_tol
)
SELECT ticker, win AS expiry_window, violation_type, m_band, volume_class, count(*) AS n_violations,
       median(magnitude_points) AS points_median, quantile_cont(magnitude_points, 0.9) AS points_p90, quantile_cont(magnitude_points, 0.99) AS points_p99,
       max(magnitude_points) AS points_max, median(magnitude_points / $va_tick_size) AS ticks_median, max(magnitude_points / $va_tick_size) AS ticks_max,
       count(*) FILTER (WHERE magnitude_points <= $va_tick_size) AS n_within_1_tick,
       count(*) FILTER (WHERE magnitude_points > $va_tick_size AND magnitude_points <= 5 * $va_tick_size) AS n_1_to_5_ticks,
       count(*) FILTER (WHERE magnitude_points > 5 * $va_tick_size) AS n_over_5_ticks
FROM x GROUP BY ALL ORDER BY ticker, expiry_window, violation_type, m_band, volume_class;

-- name: E_bounds_worst
-- description: the 100 largest bound violations per ticker at the base rate (deterministic order), for manual inspection.
WITH b AS (
    SELECT o.*, exp(-$va_rate_base * o.dte_sessions / $va_sessions_per_year) AS df
    FROM res.va_obs o WHERE o.is_priced AND o.F > 0 AND o.dte_sessions IS NOT NULL
),
v AS (
    SELECT *, df * CASE WHEN option_type = $call_code THEN greatest(F - strike, 0) ELSE greatest(strike - F, 0) END AS lower_b,
              df * CASE WHEN option_type = $call_code THEN F ELSE strike END AS upper_b FROM b
),
x AS (
    SELECT ticker, win, trade_date, normalised_expiry, dte_sessions, strike, option_type, F, close, volume, last, settlement_price,
           CASE WHEN close < lower_b - $va_price_tol THEN 'lower' ELSE 'upper' END AS violation_type,
           CASE WHEN close < lower_b - $va_price_tol THEN lower_b - close ELSE close - upper_b END AS magnitude_points
    FROM v WHERE close < lower_b - $va_price_tol OR close > upper_b + $va_price_tol
)
SELECT * FROM x QUALIFY row_number() OVER (PARTITION BY ticker ORDER BY magnitude_points DESC, trade_date, normalised_expiry, strike, option_type) <= 100
ORDER BY ticker, magnitude_points DESC, trade_date, normalised_expiry, strike, option_type;

-- ===================================== F. Put-call parity =====================================
-- Matched pairs: same ticker, window, trade_date, normalised_expiry and strike; both legs priced. residual = (C - P) - df*(F - K); bps of forward.

-- name: F_parity_summary
-- description: base-rate parity deviation in bps of the forward, by DTE bucket, moneyness band and liquidity of the pair (both legs traded / one / neither). Diagnostic only.
WITH pairs AS (
    SELECT c.ticker, c.win, c.dte_bucket, c.m_band, c.F, c.close AS c_close, p.close AS p_close, c.strike, c.dte_sessions,
           CASE WHEN coalesce(c.volume, 0) > 0 AND coalesce(p.volume, 0) > 0 THEN 'both_traded'
                WHEN coalesce(c.volume, 0) > 0 OR coalesce(p.volume, 0) > 0 THEN 'one_leg_traded' ELSE 'neither_traded' END AS liquidity
    FROM res.va_obs c
    JOIN res.va_obs p ON p.ticker = c.ticker AND p.win = c.win AND p.trade_date = c.trade_date AND p.normalised_expiry = c.normalised_expiry
                     AND p.strike = c.strike AND p.option_type = $put_code
    WHERE c.option_type = $call_code AND c.is_priced AND p.is_priced AND c.F > 0 AND c.dte_sessions IS NOT NULL
),
r AS (
    SELECT *, 10000 * ((c_close - p_close) - exp(-$va_rate_base * dte_sessions / $va_sessions_per_year) * (F - strike)) / F AS resid_bps FROM pairs
)
SELECT ticker, win AS expiry_window, dte_bucket, m_band, liquidity, count(*) AS n_pairs,
       median(resid_bps) AS signed_median_bps, median(abs(resid_bps)) AS abs_median_bps, quantile_cont(abs(resid_bps), 0.9) AS abs_p90_bps,
       quantile_cont(abs(resid_bps), 0.99) AS abs_p99_bps, max(abs(resid_bps)) AS abs_max_bps
FROM r GROUP BY ALL ORDER BY ticker, expiry_window, min(dte_sessions), m_band, liquidity;

-- name: F_parity_exceedance
-- description: share of matched pairs whose |parity deviation| exceeds each configured bps level (base rate).
WITH lv AS (SELECT unnest(CAST($va_parity_bps_levels AS DOUBLE[])) AS bps_level),
pairs AS (
    SELECT c.ticker, c.win, c.dte_bucket, c.F, c.close AS c_close, p.close AS p_close, c.strike, c.dte_sessions,
           CASE WHEN coalesce(c.volume, 0) > 0 AND coalesce(p.volume, 0) > 0 THEN 'both_traded'
                WHEN coalesce(c.volume, 0) > 0 OR coalesce(p.volume, 0) > 0 THEN 'one_leg_traded' ELSE 'neither_traded' END AS liquidity
    FROM res.va_obs c
    JOIN res.va_obs p ON p.ticker = c.ticker AND p.win = c.win AND p.trade_date = c.trade_date AND p.normalised_expiry = c.normalised_expiry
                     AND p.strike = c.strike AND p.option_type = $put_code
    WHERE c.option_type = $call_code AND c.is_priced AND p.is_priced AND c.F > 0 AND c.dte_sessions IS NOT NULL
),
r AS (SELECT *, 10000 * ((c_close - p_close) - exp(-$va_rate_base * dte_sessions / $va_sessions_per_year) * (F - strike)) / F AS resid_bps FROM pairs)
SELECT r.ticker, r.win AS expiry_window, r.dte_bucket, r.liquidity, l.bps_level, count(*) AS n_pairs,
       count(*) FILTER (WHERE abs(r.resid_bps) > l.bps_level) AS n_exceeding,
       round(count(*) FILTER (WHERE abs(r.resid_bps) > l.bps_level) * 1.0 / count(*), 6) AS share_exceeding
FROM r CROSS JOIN lv l GROUP BY ALL ORDER BY ticker, expiry_window, min(r.dte_sessions), liquidity, bps_level;

-- name: F_parity_rate_sensitivity
-- description: parity deviation under each rate scenario (all matched pairs), to show how much of it a discounting assumption could explain.
WITH rt AS (SELECT unnest(CAST($va_rates AS DOUBLE[])) AS rate),
pairs AS (
    SELECT c.ticker, c.win, c.F, c.close AS c_close, p.close AS p_close, c.strike, c.dte_sessions
    FROM res.va_obs c
    JOIN res.va_obs p ON p.ticker = c.ticker AND p.win = c.win AND p.trade_date = c.trade_date AND p.normalised_expiry = c.normalised_expiry
                     AND p.strike = c.strike AND p.option_type = $put_code
    WHERE c.option_type = $call_code AND c.is_priced AND p.is_priced AND c.F > 0 AND c.dte_sessions IS NOT NULL
),
r AS (SELECT pr.*, rt.rate, 10000 * ((c_close - p_close) - exp(-rt.rate * dte_sessions / $va_sessions_per_year) * (F - strike)) / F AS resid_bps
      FROM pairs pr CROSS JOIN rt)
SELECT ticker, win AS expiry_window, rate, count(*) AS n_pairs, median(resid_bps) AS signed_median_bps, median(abs(resid_bps)) AS abs_median_bps,
       quantile_cont(abs(resid_bps), 0.95) AS abs_p95_bps
FROM r GROUP BY ALL ORDER BY ticker, expiry_window, rate;

-- ===================================== G. Integration feasibility =====================================
-- All G blocks read res.va_chain_liq: the OTM strip (puts below the forward, calls above) that survives each volume threshold.
-- volume_threshold 0 = priced (close > 0) only. No strike is added, interpolated or repaired. Chains without a matched forward are excluded (see A_expiry_matching).

-- name: G_strike_counts
SELECT ticker, win AS expiry_window, dte_bucket, min_volume AS volume_threshold, count(*) AS n_chains,
       median(n_otm_puts) AS otm_puts_median, quantile_cont(n_otm_puts, 0.05) AS otm_puts_p05, median(n_otm_calls) AS otm_calls_median,
       quantile_cont(n_otm_calls, 0.05) AS otm_calls_p05, count(*) FILTER (WHERE n_otm_puts = 0) AS n_chains_no_puts,
       count(*) FILTER (WHERE n_otm_calls = 0) AS n_chains_no_calls, count(*) FILTER (WHERE n_otm_puts = 0 OR n_otm_calls = 0) AS n_chains_one_sided,
       round(count(*) FILTER (WHERE n_otm_puts > 0 AND n_otm_calls > 0) * 1.0 / count(*), 6) AS share_two_sided,
       count(*) < $va_min_chains_group AS low_sample
FROM res.va_chain_liq GROUP BY ALL ORDER BY ticker, expiry_window, min(dte_sessions), volume_threshold;

-- name: G_truncation_points
-- description: where the qualifying strip stops: lowest OTM put and highest OTM call, as % of forward and in ATM-straddle standard deviations (chains with both sides).
SELECT ticker, win AS expiry_window, dte_bucket, min_volume AS volume_threshold, count(*) AS n_chains_two_sided,
       median(put_lo_moneyness) AS put_lowest_moneyness_median, quantile_cont(put_lo_moneyness, 0.05) AS put_lowest_moneyness_p05,
       quantile_cont(put_lo_moneyness, 0.95) AS put_lowest_moneyness_p95,
       median(call_hi_moneyness) AS call_highest_moneyness_median, quantile_cont(call_hi_moneyness, 0.05) AS call_highest_moneyness_p05,
       quantile_cont(call_hi_moneyness, 0.95) AS call_highest_moneyness_p95,
       median(put_range_sd) AS put_range_sd_median, quantile_cont(put_range_sd, 0.05) AS put_range_sd_p05,
       median(call_range_sd) AS call_range_sd_median, quantile_cont(call_range_sd, 0.05) AS call_range_sd_p05,
       count(*) < $va_min_chains_group AS low_sample
FROM res.va_chain_liq WHERE n_otm_puts > 0 AND n_otm_calls > 0 GROUP BY ALL ORDER BY ticker, expiry_window, min(dte_sessions), volume_threshold;

-- name: G_band_coverage
-- description: share of chains whose qualifying strip reaches at least +/- band of the forward on BOTH sides.
WITH lv AS (SELECT unnest(CAST($va_band_levels AS DOUBLE[])) AS band)
SELECT c.ticker, c.win AS expiry_window, c.dte_bucket, c.min_volume AS volume_threshold, l.band, count(*) AS n_chains,
       count(*) FILTER (WHERE c.min_put_strike <= c.F * (1 - l.band) AND c.max_call_strike >= c.F * (1 + l.band)) AS n_chains_covering,
       round(count(*) FILTER (WHERE c.min_put_strike <= c.F * (1 - l.band) AND c.max_call_strike >= c.F * (1 + l.band)) * 1.0 / count(*), 6) AS share_covering,
       count(*) < $va_min_chains_group AS low_sample
FROM res.va_chain_liq c CROSS JOIN lv l GROUP BY ALL ORDER BY ticker, expiry_window, min(c.dte_sessions), volume_threshold, band;

-- name: G_sd_coverage
-- description: share of chains reaching +/- s ATM-straddle standard deviations on both sides (scale proxy = straddle / (sqrt(2/pi) F); chains without a priced ATM pair are excluded and counted).
WITH lv AS (SELECT unnest(CAST($va_sd_levels AS DOUBLE[])) AS sd_level)
SELECT c.ticker, c.win AS expiry_window, c.dte_bucket, c.min_volume AS volume_threshold, l.sd_level, count(*) AS n_chains,
       count(*) FILTER (WHERE c.sigma_sqrt_t_proxy IS NULL) AS n_chains_without_scale,
       count(*) FILTER (WHERE c.put_range_sd >= l.sd_level AND c.call_range_sd >= l.sd_level) AS n_chains_covering,
       round(count(*) FILTER (WHERE c.put_range_sd >= l.sd_level AND c.call_range_sd >= l.sd_level) * 1.0
             / nullif(count(*) FILTER (WHERE c.sigma_sqrt_t_proxy IS NOT NULL), 0), 6) AS share_covering,
       count(*) < $va_min_chains_group AS low_sample
FROM res.va_chain_liq c CROSS JOIN lv l GROUP BY ALL ORDER BY ticker, expiry_window, min(c.dte_sessions), volume_threshold, sd_level;

-- name: G_gap_distribution
-- description: largest gap between adjacent qualifying OTM strikes in a chain, as a fraction of forward; chains with fewer than two qualifying strikes have no gap.
WITH lv AS (SELECT unnest(CAST($va_gap_levels AS DOUBLE[])) AS gap_level)
SELECT c.ticker, c.win AS expiry_window, c.dte_bucket, c.min_volume AS volume_threshold, l.gap_level, count(*) AS n_chains,
       count(*) FILTER (WHERE c.max_gap_pct IS NULL) AS n_chains_without_gap, median(c.max_gap_pct) AS max_gap_median,
       quantile_cont(c.max_gap_pct, 0.95) AS max_gap_p95, max(c.max_gap_pct) AS max_gap_max,
       count(*) FILTER (WHERE c.max_gap_pct > l.gap_level) AS n_chains_gap_above_level,
       round(count(*) FILTER (WHERE c.max_gap_pct > l.gap_level) * 1.0 / nullif(count(*) FILTER (WHERE c.max_gap_pct IS NOT NULL), 0), 6) AS share_gap_above_level,
       count(*) < $va_min_chains_group AS low_sample
FROM res.va_chain_liq c CROSS JOIN lv l GROUP BY ALL ORDER BY ticker, expiry_window, min(c.dte_sessions), volume_threshold, gap_level;


-- ===================================== A''. Cycle validation (hard checks; a failure aborts the run after the CSVs are written) =====================================

-- name: A_cycle_validation
-- description: rolling-cycle integrity over the selected observations. Hard checks: no NULL/negative DTE, no duplicate keys, one cycle per chain, current-role contracts expire at the cycle's current expiry, next-role contracts at its next expiry, nothing expires after the cycle's next expiry, next expiry is the successor in monthly_expiry_windows, dates inside the window. info_* rows describe first/last cycles and incomplete cycles.
WITH chk AS (
    SELECT 'dte_non_null_every_selected_observation' AS check_name, count(*) AS n_checked, count(*) FILTER (WHERE dte_sessions IS NULL) AS n_violations, 'selected rows' AS detail FROM res.va_obs
    UNION ALL SELECT 'dte_non_negative_every_selected_observation', count(*), count(*) FILTER (WHERE dte_sessions < 0), 'selected rows' FROM res.va_obs
    UNION ALL SELECT 'no_duplicate_observation_keys', count(*), count(*) - count(DISTINCT (instrument_key, trade_date)), '(instrument_key, trade_date)' FROM res.va_obs
    UNION ALL SELECT 'every_chain_has_exactly_one_cycle_attribution', count(*),
           count(*) FILTER (WHERE cycle_current_expiry IS NULL OR (win = 'current' AND cycle_current_expiry <> normalised_expiry) OR (win = 'next' AND cycle_current_expiry <> near_expiry)),
           'cycle_current_expiry = the contract expiry (role current) or the current monthly expiry on that date (role next)' FROM res.va_chain
    UNION ALL SELECT 'current_role_contract_is_cycle_current', count(*) FILTER (WHERE win = 'current'),
           count(*) FILTER (WHERE win = 'current' AND normalised_expiry <> cycle_current_expiry), '' FROM res.va_obs
    UNION ALL SELECT 'next_role_contract_is_cycle_next', count(*) FILTER (WHERE win = 'next'),
           count(*) FILTER (WHERE win = 'next' AND normalised_expiry IS DISTINCT FROM cycle_next_expiry), '' FROM res.va_obs
    UNION ALL SELECT 'no_contract_expires_after_cycle_next_expiry', count(*) FILTER (WHERE cycle_next_expiry IS NOT NULL),
           count(*) FILTER (WHERE cycle_next_expiry IS NOT NULL AND normalised_expiry > cycle_next_expiry), 'no leakage of later maturities into a cycle' FROM res.va_obs
    UNION ALL SELECT 'cycle_next_is_successor_in_monthly_windows', count(*) FILTER (WHERE c.cycle_next_expiry IS NOT NULL),
           count(*) FILTER (WHERE c.cycle_next_expiry IS NOT NULL AND NOT EXISTS (
               SELECT 1 FROM {{va_windows_view}} w WHERE w.ticker = c.ticker AND w.previous_expiry = c.cycle_current_expiry AND w.current_expiry = c.cycle_next_expiry)),
           '' FROM res.va_cycles c
    UNION ALL SELECT 'observation_dates_inside_window', count(*),
           count(*) FILTER (WHERE NOT (trade_date > window_start_expiry AND trade_date <= window_end_expiry)), '(start exclusive, end inclusive)' FROM res.va_obs
    UNION ALL SELECT 'info_first_cycle:' || ticker, 1, 0, CAST(cycle_current_expiry AS VARCHAR) || ' / ' || coalesce(CAST(cycle_next_expiry AS VARCHAR), 'none') FROM res.va_cycles WHERE is_first_cycle
    UNION ALL SELECT 'info_last_cycle:' || ticker, 1, 0, CAST(cycle_current_expiry AS VARCHAR) || ' / ' || coalesce(CAST(cycle_next_expiry AS VARCHAR), 'none (next maturity not in monthly_expiry_windows)') FROM res.va_cycles WHERE is_last_cycle
    UNION ALL SELECT 'info_cycles_total:' || ticker, count(*), 0, 'cycles with at least one chain; next-maturity phases absent in ' || count(*) FILTER (WHERE phase2_absent) || ', own-cycle phase absent in ' || count(*) FILTER (WHERE phase3_absent) FROM res.va_cycles GROUP BY ticker
)
SELECT check_name, n_checked, n_violations, n_violations = 0 AS passed, detail FROM chk ORDER BY check_name;

-- ===================================== H. Historical aggregation across monthly cycles =====================================
-- Unit of aggregation: a chain belongs to exactly ONE cycle (cycle_current_expiry = the current monthly expiry on that date), so nothing is double counted:
-- phase 1 (C in its cycle) and phase 2 (N in C's cycle) are this cycle's current/next roles; phase 3 (N in its own cycle) is the NEXT cycle's current role.
-- maturity_role: 'current' = contract expiring at the cycle's current expiry; 'next' = contract expiring at the following monthly expiry.
-- Cycle-level rows are kept (H_cycle_*); cross-cycle distributions use only cycle cells with at least va_min_chains_cycle chains (n_cycles_adequate) and always show n_cycles_total/n_chains.

-- name: H_cycle_inventory
-- description: one row per ticker and monthly cycle with chain counts for the three phases, date coverage, DTE range and edge flags (first cycle, last cycle, next maturity not in the windows view).
SELECT * FROM res.va_cycles ORDER BY ticker, cycle_current_expiry;

-- name: H_cycle_strip
-- description: strip metrics per cycle x maturity role x DTE group x volume threshold (all cycle cells, low_sample flagged).
SELECT * FROM res.va_cycle_strip ORDER BY ticker, cycle_current_expiry, maturity_role, dte_group, volume_threshold;

-- name: H_cycle_band_coverage
-- description: share of chains reaching +/- band of the forward on both sides, per cycle x role x DTE group x volume threshold x band.
SELECT * FROM res.va_cycle_band ORDER BY ticker, cycle_current_expiry, maturity_role, dte_group, volume_threshold, band;

-- name: H_historical_strip_summary
-- description: distribution ACROSS cycles of cycle-level strike counts, two-sidedness, truncation and gaps. cycles_* columns use adequately sampled cycle cells only; the 'worst' columns name the weakest cycle, so pooling cannot hide it.
SELECT ticker, maturity_role, dte_group, volume_threshold, count(*) AS n_cycles_total, count(*) FILTER (WHERE NOT low_sample) AS n_cycles_adequate, sum(n_chains) AS n_chains,
       quantile_cont(puts_median, 0.1) FILTER (WHERE NOT low_sample) AS cycles_puts_median_p10, median(puts_median) FILTER (WHERE NOT low_sample) AS cycles_puts_median_median,
       quantile_cont(puts_median, 0.9) FILTER (WHERE NOT low_sample) AS cycles_puts_median_p90, min(puts_median) FILTER (WHERE NOT low_sample) AS cycles_puts_median_worst,
       quantile_cont(calls_median, 0.1) FILTER (WHERE NOT low_sample) AS cycles_calls_median_p10, median(calls_median) FILTER (WHERE NOT low_sample) AS cycles_calls_median_median,
       quantile_cont(calls_median, 0.9) FILTER (WHERE NOT low_sample) AS cycles_calls_median_p90, min(calls_median) FILTER (WHERE NOT low_sample) AS cycles_calls_median_worst,
       min(share_two_sided) FILTER (WHERE NOT low_sample) AS cycles_two_sided_worst, quantile_cont(share_two_sided, 0.1) FILTER (WHERE NOT low_sample) AS cycles_two_sided_p10,
       median(share_two_sided) FILTER (WHERE NOT low_sample) AS cycles_two_sided_median,
       median(put_lo_median) FILTER (WHERE NOT low_sample) AS cycles_put_lowest_moneyness_median, max(put_lo_median) FILTER (WHERE NOT low_sample) AS cycles_put_lowest_moneyness_worst,
       median(call_hi_median) FILTER (WHERE NOT low_sample) AS cycles_call_highest_moneyness_median, min(call_hi_median) FILTER (WHERE NOT low_sample) AS cycles_call_highest_moneyness_worst,
       median(max_gap_median) FILTER (WHERE NOT low_sample) AS cycles_max_gap_median, quantile_cont(max_gap_median, 0.9) FILTER (WHERE NOT low_sample) AS cycles_max_gap_p90,
       max(max_gap_p95) FILTER (WHERE NOT low_sample) AS cycles_max_gap_p95_worst
FROM res.va_cycle_strip GROUP BY ALL ORDER BY ticker, maturity_role, dte_group, volume_threshold;

-- name: H_historical_band_coverage
-- description: cross-cycle distribution of band coverage (see va_hist_band): cycle share min/p10/median/p90, share of cycles with >=90% / >=50% / 0% of chains covered, and the pooled chain share for reference.
SELECT * FROM res.va_hist_band ORDER BY ticker, maturity_role, dte_group, volume_threshold, band;

-- name: H_weakest_cycles
-- description: the va_weakest_cycles_n lowest-coverage adequately sampled cycles per ticker x role x DTE group x volume threshold x band.
SELECT * FROM (
    SELECT ticker, cycle_current_expiry, cycle_next_expiry, maturity_role, dte_group, volume_threshold, band, n_chains, n_covering, share_covering,
           row_number() OVER (PARTITION BY ticker, maturity_role, dte_group, volume_threshold, band ORDER BY share_covering, cycle_current_expiry) AS rank_from_worst
    FROM res.va_cycle_band WHERE NOT low_sample
) WHERE rank_from_worst <= $va_weakest_cycles_n ORDER BY ticker, maturity_role, dte_group, volume_threshold, band, rank_from_worst;

-- name: H_role_comparison
-- description: next-maturity versus current-maturity band coverage (cross-cycle median of cycle shares) for each ticker, DTE group, volume threshold and band.
SELECT a.ticker, a.dte_group, a.volume_threshold, a.band,
       a.cycle_share_median AS current_role_cycle_median_share, b.cycle_share_median AS next_role_cycle_median_share,
       b.cycle_share_median - a.cycle_share_median AS next_minus_current,
       a.n_cycles_adequate AS current_role_cycles_adequate, b.n_cycles_adequate AS next_role_cycles_adequate,
       a.n_chains AS current_role_chains, b.n_chains AS next_role_chains
FROM res.va_hist_band a JOIN res.va_hist_band b
  ON a.ticker = b.ticker AND a.dte_group = b.dte_group AND a.volume_threshold = b.volume_threshold AND a.band = b.band
WHERE a.maturity_role = 'current' AND b.maturity_role = 'next'
ORDER BY a.ticker, a.dte_group, a.volume_threshold, a.band;

-- name: H_ticker_comparison
-- description: ticker versus ticker band coverage (cross-cycle median of cycle shares), per maturity role, DTE group, volume threshold and band. Never pooled.
SELECT a.maturity_role, a.dte_group, a.volume_threshold, a.band, a.ticker AS ticker_a, b.ticker AS ticker_b,
       a.cycle_share_median AS median_cycle_share_a, b.cycle_share_median AS median_cycle_share_b, a.cycle_share_median - b.cycle_share_median AS a_minus_b,
       a.n_cycles_adequate AS cycles_adequate_a, b.n_cycles_adequate AS cycles_adequate_b, a.n_chains AS chains_a, b.n_chains AS chains_b
FROM res.va_hist_band a JOIN res.va_hist_band b
  ON a.maturity_role = b.maturity_role AND a.dte_group = b.dte_group AND a.volume_threshold = b.volume_threshold AND a.band = b.band AND a.ticker < b.ticker
ORDER BY a.maturity_role, a.dte_group, a.volume_threshold, a.band, ticker_a, ticker_b;
