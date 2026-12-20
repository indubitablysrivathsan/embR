-- name: iv_inputs
-- table: res.iv_inputs
-- description: one row per (instrument_key, trade_date) in the NIFTY/BANKNIFTY one-month normalised universe within the secondary moneyness envelope, with futures match, eligibility and quality flags. No rows are deleted; ineligible rows carry iv_exclusion_reason.
-- Every expiry-sensitive operation uses normalised_expiry from the pre-built normalised views (iv_opt_view, iv_fut_view in config/methodology.yaml).
-- dte_norm is recomputed from normalised_expiry; the view's days_to_expiry is carried as dte_raw for traceability only.
CREATE OR REPLACE TABLE res.iv_inputs AS
WITH base AS (
    SELECT
        o.ticker, o.trade_date, o.instrument_key, o.instrument_name,
        o.expiry AS expiry_raw, o.normalised_expiry,
        date_diff('day', o.trade_date, o.normalised_expiry) AS dte_norm,
        o.days_to_expiry AS dte_raw,
        o.strike, o.option_type,
        o.underlying_price, x.close AS index_close,
        f.instrument_key AS fut_instrument_key, f.close AS fut_close,
        o.close, o.last, o.settlement_price, o.volume, o.trade_count, o.open_interest,
        abs(o.strike / nullif(o.underlying_price, 0) - 1) AS moneyness_abs
    FROM {{iv_opt_view}} o
    LEFT JOIN {{iv_fut_view}} f
           ON f.ticker = o.ticker
          AND f.trade_date = o.trade_date
          AND f.normalised_expiry = o.normalised_expiry
    LEFT JOIN {{iv_idx_view}} x
           ON x.ticker = o.ticker
          AND x.trade_date = o.trade_date
    WHERE list_contains($tickers, o.ticker)
),
banded AS (
    SELECT *,
        CASE WHEN moneyness_abs IS NULL THEN 'unbanded'
             WHEN moneyness_abs <= $iv_max_moneyness_primary THEN 'primary'
             WHEN moneyness_abs <= $iv_max_moneyness_secondary THEN 'secondary'
             ELSE 'outside' END AS moneyness_band,
        CASE
            WHEN dte_norm IS NULL OR dte_norm <= 0 THEN 'dte_not_positive'
            WHEN option_type NOT IN ($call_code, $put_code) THEN 'invalid_option_type'
            WHEN fut_close IS NULL THEN 'no_matching_futures'
            WHEN fut_close <= 0 THEN 'non_positive_futures_close'
            WHEN underlying_price IS NULL OR underlying_price <= 0 THEN 'invalid_underlying'
            WHEN strike IS NULL OR strike <= 0 THEN 'invalid_strike'
            WHEN close IS NULL OR close <= 0 THEN 'non_positive_close'
            WHEN volume IS NULL OR volume <= 0 THEN 'zero_volume'
            WHEN open_interest IS NULL OR open_interest <= 0 THEN 'zero_open_interest'
            ELSE NULL END AS iv_exclusion_reason
    FROM base
),
cand AS (
    SELECT * FROM banded WHERE moneyness_band <> 'outside'
),
pairs AS (
    -- CE/PE pairs at the same ticker/date/normalised expiry/strike, both legs eligible. Diagnostic only (base rate).
    SELECT c.ticker, c.trade_date, c.normalised_expiry, c.strike,
           (c.close - p.close) - exp(-$iv_rate_base * c.dte_norm / $iv_day_count_basis) * (c.fut_close - c.strike) AS parity_residual
    FROM cand c
    JOIN cand p
      ON p.ticker = c.ticker AND p.trade_date = c.trade_date
     AND p.normalised_expiry = c.normalised_expiry AND p.strike = c.strike
    WHERE c.option_type = $call_code AND p.option_type = $put_code
      AND c.iv_exclusion_reason IS NULL AND p.iv_exclusion_reason IS NULL
)
SELECT
    row_number() OVER (ORDER BY c.ticker, c.trade_date, c.normalised_expiry, c.strike, c.option_type) AS iv_row_id,
    c.*,
    c.iv_exclusion_reason IS NULL AS iv_eligible,
    (c.option_type = $call_code AND c.strike >= c.fut_close) OR (c.option_type = $put_code AND c.strike <= c.fut_close) AS is_otm_vs_forward,
    coalesce(c.volume < $iv_thin_volume, FALSE) AS flag_thin_volume,
    coalesce(c.close <= $price_floor, FALSE) AS flag_close_at_price_floor,
    coalesce(abs(c.settlement_price - c.close) > $iv_settle_close_rel_tol * c.close, FALSE) AS flag_settle_close_diverge,
    c.last IS NOT NULL AS has_last,
    coalesce(abs(c.underlying_price / nullif(c.index_close, 0) - 1) > $iv_underlying_index_rel_tol, FALSE) AS flag_underlying_index_mismatch,
    c.dte_norm IS DISTINCT FROM c.dte_raw AS flag_dte_norm_differs_raw,
    pr.parity_residual,
    abs(pr.parity_residual) / nullif(c.underlying_price, 0) AS parity_residual_pct_spot,
    CASE WHEN pr.parity_residual IS NULL THEN 'no_pair'
         WHEN abs(pr.parity_residual) / nullif(c.underlying_price, 0) > $iv_parity_extreme_pct_spot THEN 'extreme'
         WHEN abs(pr.parity_residual) / nullif(c.underlying_price, 0) > $iv_parity_flag_pct_spot THEN 'elevated'
         ELSE 'ok' END AS parity_flag
FROM cand c
LEFT JOIN pairs pr
       ON pr.ticker = c.ticker AND pr.trade_date = c.trade_date
      AND pr.normalised_expiry = c.normalised_expiry AND pr.strike = c.strike
ORDER BY c.ticker, c.trade_date, c.normalised_expiry, c.strike, c.option_type
