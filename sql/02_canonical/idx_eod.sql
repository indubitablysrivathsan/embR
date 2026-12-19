-- Index levels from market_activity_index. ticker comes from canon.ref_index_map (config/universe.yaml);
-- unmapped index names keep ticker = NULL.
CREATE OR REPLACE VIEW canon.idx_eod AS
SELECT
    m.ticker,
    CAST(i.trade_date AS DATE) AS trade_date,
    i.index_name,
    CAST(i.prev_close AS DOUBLE) AS prev_close,
    CAST(i.open AS DOUBLE) AS open,
    CAST(i.high AS DOUBLE) AS high,
    CAST(i.low AS DOUBLE) AS low,
    CAST(i.close AS DOUBLE) AS close,
    CAST(i.gain_loss AS DOUBLE) AS gain_loss
FROM stg.market_activity_index i
LEFT JOIN canon.ref_index_map m
       ON m.index_name_norm = lower(trim(i.index_name));
