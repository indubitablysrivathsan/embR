-- Independent checks of stg.contract_terms. Each block returns (check_name, n_checked, n_violations).

-- name: C01_row_counts_by_ticker_type_year
WITH s AS (SELECT upper(trim(i.ticker)) t, i.instrument_type k, year(CAST(c.trade_date AS DATE)) y, count(*) n
           FROM src.instrument_contract_daily c JOIN src.instruments i USING (instrument_key)
           WHERE i.instrument_type IN ({{types}}) AND upper(trim(i.ticker)) IN ({{tickers}}) GROUP BY ALL),
     d AS (SELECT ticker t, instrument_type k, year(trade_date) y, count(*) n FROM stg.contract_terms GROUP BY ALL)
SELECT 'row_counts_by_ticker_type_year', count(*), count(*) FILTER (WHERE s.n IS DISTINCT FROM d.n)
FROM s FULL JOIN d USING (t, k, y);

-- name: C02_exact_lot_size
SELECT 'source_lot_size_equals_imported', count(*), count(*) FILTER (WHERE s.instrument_key IS NULL OR d.source_instrument_key IS NULL OR s.lot_size IS DISTINCT FROM d.lot_size)
FROM (SELECT c.instrument_key, CAST(c.trade_date AS DATE) trade_date, c.lot_size
      FROM src.instrument_contract_daily c JOIN src.instruments i USING (instrument_key)
      WHERE i.instrument_type IN ({{types}}) AND upper(trim(i.ticker)) IN ({{tickers}})) s
FULL JOIN stg.contract_terms d ON d.source_instrument_key = s.instrument_key AND d.trade_date = s.trade_date;

-- name: C03_unique_contract_date
SELECT 'one_record_per_contract_date', count(*), count(*) FILTER (WHERE n > 1)
FROM (SELECT count(*) n FROM stg.contract_terms GROUP BY source_instrument_key, trade_date);

-- name: C04_conflicting_normalised_identity
SELECT 'no_conflicting_terms_per_normalised_identity_date', count(*), count(*) FILTER (WHERE n > 1)
FROM (SELECT count(DISTINCT coalesce(CAST(lot_size AS VARCHAR), 'null')) n FROM stg.contract_terms
      GROUP BY ticker, instrument_type, normalised_expiry, CASE WHEN instrument_type = 'IDO' THEN strike END,
               CASE WHEN instrument_type = 'IDO' THEN option_type END, trade_date);
