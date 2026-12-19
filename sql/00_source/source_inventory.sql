-- Each block is independent; a block that fails (e.g. a column is absent) is logged and skipped.

-- name: instruments_by_type
SELECT instrument_type, count(*) AS n_rows, count(DISTINCT ticker) AS n_tickers
FROM {{src}}.instruments
GROUP BY instrument_type
ORDER BY n_rows DESC;

-- name: index_option_tickers
SELECT ticker, count(*) AS n_contracts, min(expiry) AS first_expiry, max(expiry) AS last_expiry,
       ticker IN (SELECT unnest($tickers)) AS in_universe
FROM {{src}}.instruments
WHERE instrument_type = $option_type
GROUP BY ticker
ORDER BY in_universe DESC, n_contracts DESC;

-- name: options_analytics_by_ticker
SELECT ticker, count(*) AS n_rows, min(trade_date) AS first_date, max(trade_date) AS last_date,
       count(DISTINCT expiry) AS n_expiries
FROM {{src}}.options_analytics
WHERE ticker IN (SELECT unnest($tickers))
GROUP BY ticker
ORDER BY ticker;

-- name: futures_analytics_by_ticker
SELECT ticker, count(*) AS n_rows, min(trade_date) AS first_date, max(trade_date) AS last_date,
       count(DISTINCT expiry) AS n_expiries
FROM {{src}}.futures_analytics
WHERE ticker IN (SELECT unnest($tickers))
GROUP BY ticker
ORDER BY ticker;

-- name: market_activity_index_names
SELECT index_name, count(*) AS n_rows, min(trade_date) AS first_date, max(trade_date) AS last_date
FROM {{src}}.market_activity_index
GROUP BY index_name
ORDER BY index_name;

-- name: fo_volatility_tickers
SELECT ticker, count(*) AS n_rows, min(trade_date) AS first_date, max(trade_date) AS last_date
FROM {{src}}.fo_volatility
WHERE ticker IN (SELECT unnest($tickers))
GROUP BY ticker
ORDER BY ticker;

-- name: contract_daily_coverage
SELECT min(trade_date) AS first_date, max(trade_date) AS last_date, count(*) AS n_rows
FROM {{src}}.instrument_contract_daily;
