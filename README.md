# embR - NSE implied-volatility research infrastructure

Reproducible Python + DuckDB pipeline for NSE index options research (NIFTY, BANKNIFTY; FINNIFTY, MIDCPNIFTY
conditional). Current scope is **data infrastructure and validation**; no IV model is implemented yet.

`embR` is separate from `candL`. The candL database (~24 GB) is an external **read-only** source whose path comes
from `SOURCE_DB_PATH`; it is never modified or hardcoded.

## Architecture

```
candL DuckDB (read-only, ATTACH ... READ_ONLY as "src")
        |  selective, deterministic extraction (sql/01_ingestion)
        v
data/research.duckdb
  stg.*       extracted source tables, values preserved
  canon.*     opt_eod, fut_eod (tables), idx_eod, monthly_expiries (views), ref_index_map
  res.*       chain_coverage, data_quality_audit   (future: forward_estimates, implied_variance, ...)
  meta.*      build_runs, extraction_manifest, source_schema
```

The research schema is called `res` (not `research`) because DuckDB treats the database file name
`research` as a catalog and the two names would be ambiguous.

Methodology thresholds live in `config/methodology.yaml` and reach SQL as named parameters (`$price_floor`, ...).
SQL files may hold several `-- name:` blocks, `{{template}}` variables and `-- table:` / `-- filter:` metadata
(filters are copied into the manifest).

## Windows setup (PowerShell)

```powershell
cd path\to\embR
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
Copy-Item .env.example .env
notepad .env        # set SOURCE_DB_PATH=D:\path\to\candl.duckdb  (RESEARCH_DB_PATH optional)
pytest -q
```

Stop any process that holds a write lock on the candL file first (DuckDB allows one writer or many readers).

## First run

```powershell
python scripts/init_db.py --inspect     # schemas + source schema snapshot + inventory -> data/manifests/
python scripts/build_dataset.py         # extract to stg.* and build canonical views
python scripts/run_validation.py        # reconcile, chain_coverage, all audit checks -> research/audit/audit_<run>.csv
```

Useful options: `build_dataset.py --stage | --canonical`, `--groups primary`, `--tables options_analytics instruments`,
`--skip-source-count` (skips the second source scan used for reconciliation); `run_validation.py --strict`
(exit 1 on FAIL), `--skip-chain-coverage`.

Inspect results:

```sql
SELECT status, count(*) FROM res.data_quality_audit WHERE run_id = (SELECT max(run_id) FROM meta.build_runs WHERE command = 'run_validation') GROUP BY 1;
SELECT * FROM meta.extraction_manifest ORDER BY build_ts DESC;
```

## Extraction behaviour

- Filters: universe tickers, `trade_date` window (`settings.yaml`), instrument types IDO/IDF; `market_data_daily` and
  `instrument_contract_daily` are semi-joined to staged `instruments`. `market_activity_index` is kept whole (small).
- Confirmed source schema: `options_analytics` is a per-expiry aggregate (`underlying_price`, `pe_oi`, `ce_oi`, `pcr`,
  `max_pain`), so per-strike option quotes are built from `market_data_daily` joined to `instruments` (type IDO) in
  `canon.opt_eod`; `options_analytics` is used as an independent cross-check (`opt_vs_options_analytics`).
- Only columns present in the source are selected; configured-but-absent columns are logged, never invented. The
  `instrument_type` filter on the analytics tables is applied when that column exists.
- Output is `ORDER BY` key columns, so reruns are identical. Each run records source table, filters, rendered SQL,
  parameters, columns, source total/filtered/staged row counts, date range, timestamp and config version
  (`version+hash of the three YAMLs`) in `meta.extraction_manifest` and `data/manifests/extract_<run>.json`.
- Nothing is cleaned in staging. Canonical views only rename/cast/trim (`ticker`, `option_type` upper-trimmed;
  `option_type_raw` is kept).

## Layout deviations from the brief

- `sql/01_ingestion`: one file per source table (7) instead of three files.
- `sql/03_validation/chain_coverage.sql` added: it builds `res.chain_coverage` that the coverage checks read.
- `sql/04_features/`: deferred (see its README); `scripts/run_research.py` exits with a "not implemented" message.
- `src/embr/ingestion/source.py` (not `inspect.py`), plus `runs.py`; `volatility/forward.py` is a tested
  put-call-parity helper only.

See `research/audit/open_questions.md` for the validation checklist and the evidence-producing checks.
