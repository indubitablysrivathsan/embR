-- Exported by scripts/export_research_views.py from the research database. DO NOT hand-edit the logic here;
-- re-export instead. View bodies are DuckDB's stored definitions, replayed unchanged.
-- exported_at: 2026-12-20T20:03:52Z   map_rows: 9   views: opt_eod_normalised, fut_eod_normalised, opt_monthly_1m, opt_monthly_3m   missing: none

-- name: schema_ref
CREATE SCHEMA IF NOT EXISTS ref;

-- name: expiry_date_map
-- table: ref.expiry_date_map
CREATE OR REPLACE TABLE ref.expiry_date_map AS
SELECT * FROM (VALUES
    (CAST('BANKNIFTY' AS VARCHAR), CAST('2023-06-29' AS DATE), CAST('2023-06-28' AS DATE), CAST('Bakri Id holiday adjustment' AS VARCHAR)),
    (CAST('BANKNIFTY' AS VARCHAR), CAST('2024-03-28' AS DATE), CAST('2024-03-27' AS DATE), CAST('Expiry weekday revision' AS VARCHAR)),
    (CAST('BANKNIFTY' AS VARCHAR), CAST('2024-04-25' AS DATE), CAST('2024-04-24' AS DATE), CAST('Expiry weekday revision' AS VARCHAR)),
    (CAST('BANKNIFTY' AS VARCHAR), CAST('2025-01-29' AS DATE), CAST('2025-01-30' AS DATE), CAST('Expiry weekday revision' AS VARCHAR)),
    (CAST('BANKNIFTY' AS VARCHAR), CAST('2025-02-26' AS DATE), CAST('2025-02-27' AS DATE), CAST('Expiry weekday revision' AS VARCHAR)),
    (CAST('BANKNIFTY' AS VARCHAR), CAST('2025-03-26' AS DATE), CAST('2025-03-27' AS DATE), CAST('Expiry weekday revision' AS VARCHAR)),
    (CAST('BANKNIFTY' AS VARCHAR), CAST('2025-09-25' AS DATE), CAST('2025-09-30' AS DATE), CAST('Expiry schedule realignment' AS VARCHAR)),
    (CAST('NIFTY' AS VARCHAR), CAST('2023-06-29' AS DATE), CAST('2023-06-28' AS DATE), CAST('Bakri Id holiday adjustment' AS VARCHAR)),
    (CAST('NIFTY' AS VARCHAR), CAST('2025-09-25' AS DATE), CAST('2025-09-30' AS DATE), CAST('Expiry schedule realignment' AS VARCHAR))
) AS t(ticker, raw_expiry, normalised_expiry, reason);

-- name: opt_eod_normalised
CREATE OR REPLACE VIEW main.opt_eod_normalised AS
SELECT o.*, COALESCE(m.normalised_expiry, o.expiry) AS normalised_expiry FROM canon.opt_eod AS o LEFT JOIN "ref".expiry_date_map AS m ON (((m.ticker = o.ticker) AND (m.raw_expiry = o.expiry)));

-- name: fut_eod_normalised
CREATE OR REPLACE VIEW main.fut_eod_normalised AS
SELECT f.*, COALESCE(m.normalised_expiry, f.expiry) AS normalised_expiry FROM canon.fut_eod AS f LEFT JOIN "ref".expiry_date_map AS m ON (((m.ticker = f.ticker) AND (m.raw_expiry = f.expiry)));

-- name: opt_monthly_1m
CREATE OR REPLACE VIEW main.opt_monthly_1m AS
SELECT o.*, w.previous_expiry AS window_start_expiry, w.current_expiry AS window_end_expiry FROM research.opt_eod_normalised AS o INNER JOIN research.monthly_expiry_windows AS w ON (((o.ticker = w.ticker) AND (o.normalised_expiry = w.current_expiry))) WHERE ((w.previous_expiry IS NOT NULL) AND (o.trade_date > w.previous_expiry) AND (o.trade_date <= w.current_expiry));

-- name: opt_monthly_3m
CREATE OR REPLACE VIEW main.opt_monthly_3m AS
SELECT o.*, w.third_previous_expiry AS window_start_expiry, w.current_expiry AS window_end_expiry FROM research.opt_eod_normalised AS o INNER JOIN research.monthly_expiry_windows AS w ON (((o.ticker = w.ticker) AND (o.normalised_expiry = w.current_expiry))) WHERE ((w.third_previous_expiry IS NOT NULL) AND (o.trade_date > w.third_previous_expiry) AND (o.trade_date <= w.current_expiry));
