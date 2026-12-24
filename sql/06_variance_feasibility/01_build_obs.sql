-- name: va_obs_all
-- table: res.va_obs_all
-- description: every candidate row of both monthly windows, attributed to a monthly cycle (cycle_current_expiry = the current monthly expiry on that date, cycle_next_expiry = its successor), with its selection status (selected / exclusion_reason) against the configured maturity pair. One row per (instrument_key, trade_date) for the two monthly windows. 'current' = contracts expiring at the current monthly expiry, observed in (previous expiry, current expiry] (existing opt_monthly_1m view). 'next' = contracts expiring at the NEXT monthly expiry, observed over the same dates, i.e. in (second-previous expiry, previous expiry] of that contract. Windows are disjoint per contract. No rows are dropped; unmatched forwards and calendar gaps are kept as NULLs.
-- Maturity convention: dte_sessions = session_idx(normalised_expiry) - session_idx(trade_date). Trade date is excluded and the expiry session is included in the remaining count, so the expiry day itself is 0 and the session before it is 1.
-- Forward = normalised futures close with the same ticker, trade_date and normalised_expiry. OTM/ITM side is defined against that forward.
CREATE OR REPLACE TABLE res.va_obs_all AS
WITH w1 AS (
    SELECT o.ticker, 'current' AS win, o.trade_date, o.normalised_expiry, o.normalised_expiry AS near_expiry,
           o.window_start_expiry, o.window_end_expiry,
           o.instrument_key, o.strike, o.option_type, o.close, o.last, o.settlement_price, o.volume, o.trade_count, o.open_interest
    FROM {{va_opt_view_current}} o
    WHERE list_contains($tickers, o.ticker)
),
w2win AS (
    -- contract expiring at n.current_expiry (the NEXT monthly), observed while c.current_expiry (= n.previous_expiry) is the current monthly
    SELECT n.ticker, n.current_expiry AS next_expiry, n.previous_expiry AS near_expiry, c.previous_expiry AS start_expiry
    FROM {{va_windows_view}} n
    JOIN {{va_windows_view}} c ON c.ticker = n.ticker AND c.current_expiry = n.previous_expiry
    WHERE n.previous_expiry IS NOT NULL AND c.previous_expiry IS NOT NULL AND list_contains($tickers, n.ticker)
),
w2 AS (
    SELECT o.ticker, 'next' AS win, o.trade_date, o.normalised_expiry, w.near_expiry,
           w.start_expiry AS window_start_expiry, w.near_expiry AS window_end_expiry,
           o.instrument_key, o.strike, o.option_type, o.close, o.last, o.settlement_price, o.volume, o.trade_count, o.open_interest
    FROM {{va_opt_view_all}} o
    JOIN w2win w ON w.ticker = o.ticker AND o.normalised_expiry = w.next_expiry
    WHERE o.trade_date > w.start_expiry AND o.trade_date <= w.near_expiry
),
u AS (SELECT * FROM w1 UNION ALL SELECT * FROM w2),
cyc AS (
    -- rolling consecutive monthly pairs (C, N) straight from the normalised windows view: N.previous_expiry = C
    SELECT ticker, previous_expiry AS cur_exp, current_expiry AS nxt_exp
    FROM {{va_windows_view}} WHERE previous_expiry IS NOT NULL AND list_contains($tickers, ticker)
),
j AS (
    SELECT u.*, u.near_expiry AS cycle_current_expiry, cy.nxt_exp AS cycle_next_expiry, f.close AS F, f.instrument_key AS fut_instrument_key,
           cd.session_idx AS trade_session_idx, ce.session_idx AS expiry_session_idx,
           ce.session_idx - cd.session_idx AS dte_sessions,
           date_diff('day', u.trade_date, u.normalised_expiry) AS dte_calendar_days
    FROM u
    LEFT JOIN {{va_fut_view}} f ON f.ticker = u.ticker AND f.trade_date = u.trade_date AND f.normalised_expiry = u.normalised_expiry
    LEFT JOIN cyc cy ON cy.ticker = u.ticker AND cy.cur_exp = u.near_expiry
    LEFT JOIN res.va_calendar cd ON cd.trade_date = u.trade_date
    LEFT JOIN res.va_calendar ce ON ce.trade_date = u.normalised_expiry
),
k AS (
    SELECT j.*,
           j.close IS NOT NULL AND j.close > 0 AS is_priced,
           coalesce(j.volume, 0) > 0 AS has_volume,
           CASE WHEN j.F IS NULL OR j.F <= 0 OR j.strike IS NULL THEN NULL ELSE j.strike / j.F - 1 END AS moneyness,
           CASE WHEN j.dte_sessions IS NULL THEN 'unknown'
                WHEN j.dte_sessions <= 0 THEN '0'
                WHEN j.dte_sessions <= 2 THEN '1-2'
                WHEN j.dte_sessions <= 5 THEN '3-5'
                WHEN j.dte_sessions <= 10 THEN '6-10'
                WHEN j.dte_sessions <= 15 THEN '11-15'
                WHEN j.dte_sessions <= 21 THEN '16-21'
                WHEN j.dte_sessions <= 30 THEN '22-30'
                ELSE '31+' END AS dte_bucket,
           CASE WHEN j.F IS NULL OR j.F <= 0 OR j.strike IS NULL THEN 'unknown'
                WHEN j.option_type NOT IN ($call_code, $put_code) THEN 'unknown'
                WHEN j.strike = j.F THEN 'atm'
                WHEN j.option_type = $put_code AND j.strike < j.F THEN 'otm_put'
                WHEN j.option_type = $call_code AND j.strike > j.F THEN 'otm_call'
                WHEN j.option_type = $put_code THEN 'itm_put'
                ELSE 'itm_call' END AS side,
           lag(j.close) OVER w AS prev_close,
           j.trade_session_idx - lag(j.trade_session_idx) OVER w AS prev_gap_sessions
    FROM j
    WINDOW w AS (PARTITION BY j.instrument_key ORDER BY j.trade_date)
),
z AS (
    SELECT k.*,
           CASE WHEN moneyness IS NULL THEN 'unknown'
                WHEN abs(moneyness) <= 0.01 THEN '0-1%'
                WHEN abs(moneyness) <= 0.02 THEN '1-2%'
                WHEN abs(moneyness) <= 0.05 THEN '2-5%'
                WHEN abs(moneyness) <= 0.10 THEN '5-10%'
                WHEN abs(moneyness) <= 0.20 THEN '10-20%'
                ELSE '20%+' END AS m_band,
           CAST($va_pair_current_expiry AS DATE) AS pair_c, CAST($va_pair_next_expiry AS DATE) AS pair_n
    FROM k
)
SELECT row_number() OVER (ORDER BY ticker, win, trade_date, normalised_expiry, strike, option_type) AS obs_id,
       z.* EXCLUDE (pair_c, pair_n),
       CASE WHEN pair_c IS NULL THEN NULL
            WHEN win = 'current' AND normalised_expiry = pair_c THEN 'pair_current_maturity'
            WHEN win = 'next' AND normalised_expiry = pair_n AND near_expiry = pair_c THEN 'pair_next_maturity_during_current_cycle'
            WHEN win = 'current' AND normalised_expiry = pair_n THEN 'pair_next_maturity_own_cycle'
            END AS pair_phase,
       CASE WHEN pair_c IS NULL THEN dte_sessions IS NOT NULL        -- all history: only rows whose maturity can be resolved from the calendar
            WHEN win = 'current' AND normalised_expiry IN (pair_c, pair_n) THEN TRUE
            WHEN win = 'next' AND normalised_expiry = pair_n AND near_expiry = pair_c THEN TRUE
            ELSE FALSE END AS selected,
       CASE WHEN pair_c IS NULL THEN CASE WHEN dte_sessions IS NULL THEN 'dte_unresolvable_beyond_known_calendar' END
            WHEN normalised_expiry NOT IN (pair_c, pair_n) THEN 'contract_expiry_outside_selected_pair'
            WHEN NOT ((win = 'current') OR (win = 'next' AND normalised_expiry = pair_n AND near_expiry = pair_c)) THEN 'selected_expiry_in_other_phase'
            END AS exclusion_reason
FROM z
ORDER BY obs_id;

-- name: va_obs
-- table: res.va_obs
-- description: the selected observations only (all rows of va_obs_all when no pair is configured). Everything downstream reads this table.
CREATE OR REPLACE TABLE res.va_obs AS
SELECT * EXCLUDE (exclusion_reason) FROM res.va_obs_all WHERE selected ORDER BY obs_id
