-- Exported by scripts/export_research_views.py from the research database. DO NOT hand-edit the logic here;
-- re-export instead. View bodies are DuckDB's stored definitions, replayed unchanged.
-- exported_at: 2026-12-21T10:28:35Z   map_rows: 0   views: monthly_expiry_windows   tables: none   missing: none

-- name: monthly_expiry_windows
CREATE OR REPLACE VIEW main.monthly_expiry_windows AS
WITH monthly_expiries AS (SELECT DISTINCT ticker, normalised_expiry AS expiry FROM main.fut_eod_normalised WHERE ((ticker IN ('NIFTY', 'BANKNIFTY')) AND (normalised_expiry <= CAST('2026-12-31' AS DATE))))SELECT ticker, expiry AS current_expiry, lag(expiry, 1) OVER (PARTITION BY ticker ORDER BY expiry) AS previous_expiry, lag(expiry, 3) OVER (PARTITION BY ticker ORDER BY expiry) AS third_previous_expiry FROM monthly_expiries;
