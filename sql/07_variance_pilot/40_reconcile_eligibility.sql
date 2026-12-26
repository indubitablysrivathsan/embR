-- Manual reconciliation (not part of any pipeline). Read-only. Replace RUN_ID. BANKNIFTY next maturity, wing volume 10.
-- Lists (a) chains where this SQL and the v2 review disagree about "both K0 legs traded", and (b) eligible chains with a K0 leg below 10 contracts.
WITH legs AS (
    SELECT ticker, trade_date, normalised_expiry, strike AS k0,
           max(close) FILTER (WHERE option_type = 'PE') AS put_close, max(volume) FILTER (WHERE option_type = 'PE') AS put_volume,
           max(close) FILTER (WHERE option_type = 'CE') AS call_close, max(volume) FILTER (WHERE option_type = 'CE') AS call_volume,
           count(*) FILTER (WHERE option_type = 'PE') AS put_rows, count(*) FILTER (WHERE option_type = 'CE') AS call_rows
    FROM res.va_obs WHERE strike <= F
    GROUP BY ticker, trade_date, normalised_expiry, strike
    QUALIFY row_number() OVER (PARTITION BY ticker, trade_date, normalised_expiry ORDER BY strike DESC) = 1
),
review AS (
    SELECT ticker, maturity_role, CAST(trade_date AS DATE) AS trade_date, CAST(normalised_expiry AS DATE) AS normalised_expiry,
           "reason|w10|k0_both_traded" AS traded_reason, "reason|w10|k0_both_vol10" AS vol10_reason
    FROM read_csv('research/audit/variance_pilot_RUN_ID_eligibility_v2/VPE2_chain_flags.csv', header = true, all_varchar = true)
),
j AS (
    SELECT p.ticker, p.trade_date, p.normalised_expiry, p.maturity_role, p.dte_sessions, l.k0, p.k0 AS pilot_k0, p.failure_reason, p.status AS estimator_status,
           l.put_close, l.put_volume, l.call_close, l.call_volume, l.put_rows, l.call_rows,
           coalesce(p.status = 'ok' AND p.maturity_years > 0 AND l.put_close > 0 AND l.call_close > 0 AND l.put_volume > 0 AND l.call_volume > 0, false) AS sql_eligible,
           coalesce(r.traded_reason = 'eligible', false) AS review_eligible,
           r.traded_reason AS review_exclusion_reason, r.vol10_reason AS review_vol10_reason
    FROM res.vp_policy_results p
    LEFT JOIN legs l USING (ticker, trade_date, normalised_expiry)
    LEFT JOIN review r ON r.ticker = p.ticker AND r.maturity_role = p.maturity_role AND r.trade_date = p.trade_date AND r.normalised_expiry = p.normalised_expiry
    WHERE p.k0_policy = 'k0_two_leg' AND p.volume_threshold = 10 AND p.ticker = 'BANKNIFTY' AND p.maturity_role = 'next'
)
SELECT CASE WHEN sql_eligible <> review_eligible THEN 'sql_and_review_disagree' ELSE 'eligible_with_a_k0_leg_of_1_to_9_contracts' END AS why_listed, *
FROM j WHERE sql_eligible <> review_eligible OR (sql_eligible AND least(put_volume, call_volume) < 10)
ORDER BY why_listed, trade_date, normalised_expiry;
