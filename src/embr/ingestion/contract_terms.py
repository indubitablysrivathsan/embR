"""Import historical contract specifications from candL into stg.contract_terms (source read-only, transactional, idempotent).

A stored (contract, date) record is never overwritten: if the source now says something different, the import aborts.
All checks run inside the transaction; any failure rolls the import back and leaves the reports for inspection.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import duckdb
import yaml

from ..config import Settings
from ..db import attach_source, load_blocks, table_columns
from ..research.variance_pilot_eligibility import _write
from ..research.variance_spread_final import code_version, md5

TERMS = ["ticker", "instrument_type", "raw_expiry", "normalised_expiry", "strike", "option_type", "lot_size", "min_lot", "margin_pct",
         "settlement_method", "exercise_style"]
KEY = ["source_instrument_key", "trade_date"]


class ContractTermsError(RuntimeError):
    pass


def load_config(settings: Settings) -> dict:
    with open(settings.root / "config" / "contract_terms.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _quoted(values) -> str:
    return ", ".join("'" + str(v).replace("'", "''") + "'" for v in values)


def _rows(con, sql: str, args=()) -> tuple[list[str], list[list]]:
    cur = con.execute(sql, list(args))
    return [d[0] for d in cur.description], [list(r) for r in cur.fetchall()]


def timeline(con, end: str) -> list[dict]:
    """First-observed lot-size set changes per ticker and instrument type, plus both types together (ALL). Verification only."""
    _, rows = _rows(con, """
        WITH t AS (SELECT ticker, instrument_type AS kind, trade_date, lot_size FROM stg.contract_terms
                   UNION ALL SELECT ticker, 'ALL', trade_date, lot_size FROM stg.contract_terms)
        SELECT ticker, kind, trade_date, list_sort(list(DISTINCT lot_size)) FROM t
        WHERE lot_size > 0 AND trade_date <= CAST(? AS DATE) GROUP BY ALL ORDER BY ticker, kind, trade_date""", [end])
    out, last = [], {}
    for ticker, kind, day, lots in rows:
        prev = last.get((ticker, kind))
        if prev is None or prev[1] != lots:
            out.append(dict(ticker=ticker, instrument_type=kind, first_observed_date=str(day), previous_observed_date=str(prev[0]) if prev else None,
                            previous_lot_sizes=json.dumps(prev[1]) if prev else None, new_lot_sizes=json.dumps(lots), event="CHANGE" if prev else "INITIAL"))
        last[(ticker, kind)] = (day, lots)
    return out


def _reports(con) -> dict:
    """name -> (header, rows): canonical matching and identity reports."""
    have_canon = bool(table_columns(con, con.execute("SELECT current_database()").fetchone()[0], "canon", "opt_eod"))
    out = {
        "CT03_raw_expiry_collisions": _rows(con, """SELECT ticker, normalised_expiry, list_sort(list(DISTINCT raw_expiry)) AS raw_expiries, count(DISTINCT source_instrument_key) AS contracts
                                                    FROM stg.contract_terms GROUP BY ALL HAVING count(DISTINCT raw_expiry) > 1 ORDER BY ALL"""),
        "CT04_ambiguous_identities": _rows(con, """SELECT ticker, instrument_type, normalised_expiry, strike, option_type, trade_date,
                                                          list_sort(list(source_instrument_key)) AS instrument_keys, list_sort(list(DISTINCT lot_size)) AS lot_sizes
                                                   FROM (SELECT * REPLACE (CASE WHEN instrument_type = 'IDO' THEN strike END AS strike,
                                                                           CASE WHEN instrument_type = 'IDO' THEN option_type END AS option_type) FROM stg.contract_terms)
                                                   GROUP BY ALL HAVING count(*) > 1 ORDER BY ALL"""),
    }
    if not have_canon:
        return out
    con.execute("""CREATE OR REPLACE TEMP VIEW ct_prices AS
        SELECT 'IDO' AS instrument_type, ticker, trade_date, instrument_key, normalised_expiry, strike, option_type FROM main.opt_eod_normalised
        UNION ALL SELECT 'IDF', ticker, trade_date, instrument_key, normalised_expiry, NULL, NULL FROM main.fut_eod_normalised""")
    out["CT05_canonical_match_by_year"] = _rows(con, """
        SELECT p.ticker, p.instrument_type, year(p.trade_date) AS year, count(*) AS price_rows, count(d.lot_size) FILTER (WHERE d.lot_size > 0) AS with_lot_size,
               count(*) FILTER (WHERE d.source_instrument_key IS NULL) AS without_record,
               count(*) FILTER (WHERE d.source_instrument_key IS NOT NULL AND (d.ticker <> p.ticker OR d.normalised_expiry <> p.normalised_expiry
                                  OR (p.instrument_type = 'IDO' AND (d.strike <> p.strike OR d.option_type <> p.option_type)))) AS identity_mismatch
        FROM ct_prices p LEFT JOIN stg.contract_terms d ON d.source_instrument_key = p.instrument_key AND d.trade_date = p.trade_date
        WHERE p.ticker IN (SELECT DISTINCT ticker FROM stg.contract_terms) GROUP BY ALL ORDER BY ALL""")
    out["CT06_unmatched_source_contracts"] = _rows(con, """
        SELECT source_instrument_key, ticker, instrument_type, raw_expiry, normalised_expiry, strike, option_type,
               min(trade_date) AS first_date, max(trade_date) AS last_date, count(*) AS records
        FROM stg.contract_terms WHERE source_instrument_key NOT IN (SELECT instrument_key FROM ct_prices) GROUP BY ALL ORDER BY ALL""")
    out["CT07_sample_matches"] = _rows(con, """
        SELECT CASE WHEN p.instrument_type = 'IDF' THEN 'future' ELSE p.option_type END AS leg, p.ticker, p.trade_date, p.normalised_expiry, p.strike,
               p.instrument_key, d.raw_expiry, d.lot_size
        FROM ct_prices p JOIN stg.contract_terms d ON d.source_instrument_key = p.instrument_key AND d.trade_date = p.trade_date
        QUALIFY row_number() OVER (PARTITION BY p.ticker, leg, year(p.trade_date) ORDER BY p.trade_date, p.normalised_expiry, p.strike) = 1 ORDER BY ALL""")
    return out


def run(con: duckdb.DuckDBPyConnection, settings: Settings) -> dict:
    cfg = load_config(settings)
    source = settings.require_source_path()
    before = source.stat()
    attach_source(con, settings)
    out = settings.path("audit_dir") / "contract_terms"
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").unlink(missing_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fill = {"types": _quoted(cfg["instrument_types"]), "tickers": _quoted(cfg["tickers"])}
    block = load_blocks("11_contract_terms/incoming.sql")[0]
    sql = block.sql
    for k, v in fill.items():
        sql = sql.replace("{{%s}}" % k, v)
    con.execute("BEGIN")
    try:
        con.execute(sql)
        incoming = con.execute("SELECT count(*) FROM ct_incoming").fetchone()[0]
        if not incoming:
            raise ContractTermsError("source returned no contract-term records for the configured tickers and types")
        dup = con.execute("SELECT count(*) FROM (SELECT 1 FROM ct_incoming GROUP BY source_instrument_key, trade_date HAVING count(*) > 1)").fetchone()[0]
        if dup:
            raise ContractTermsError(f"{dup} (contract, date) keys appear more than once in the source; nothing imported")
        con.execute("""CREATE TABLE IF NOT EXISTS stg.contract_terms AS
                       SELECT *, CAST('' AS VARCHAR) AS source_database, CAST('' AS VARCHAR) AS import_run_id FROM ct_incoming LIMIT 0""")
        on = " AND ".join(f"d.{c} = n.{c}" for c in KEY)
        differs = " OR ".join(f"d.{c} IS DISTINCT FROM n.{c}" for c in TERMS)
        head, conflicts = _rows(con, f"SELECT n.*, d.lot_size AS stored_lot_size, d.import_run_id AS stored_run FROM ct_incoming n JOIN stg.contract_terms d ON {on} WHERE {differs} ORDER BY ALL")
        if conflicts:
            _write(out / "CT00_conflicts.csv", head, conflicts)
            raise ContractTermsError(f"{len(conflicts)} stored records differ from the source (see CT00_conflicts.csv); nothing changed")
        stored = con.execute("SELECT count(*) FROM stg.contract_terms").fetchone()[0]
        con.execute(f"""INSERT INTO stg.contract_terms SELECT n.*, ?, ? FROM ct_incoming n
                        WHERE NOT EXISTS (SELECT 1 FROM stg.contract_terms d WHERE {on})""", [source.name, run_id])
        total = con.execute("SELECT count(*) FROM stg.contract_terms").fetchone()[0]
        if total != incoming:
            raise ContractTermsError(f"table holds {total} records but the source has {incoming}: records have disappeared from the source")
        checks = []
        for b in load_blocks("11_contract_terms/checks.sql"):
            q = b.sql
            for k, v in fill.items():
                q = q.replace("{{%s}}" % k, v)
            checks.append(list(con.execute(q).fetchone()))
        history = timeline(con, cfg["timeline_end"])
        for ticker, expected in cfg["expected_timeline"].items():
            got = [[h["first_observed_date"], json.loads(h["new_lot_sizes"])] for h in history if h["ticker"] == ticker and h["instrument_type"] == "ALL"]
            checks.append([f"verified_timeline_{ticker}", len(expected), sum(a != b for a, b in zip(got, expected)) + abs(len(got) - len(expected))])
        early = con.execute("SELECT count(*) FROM stg.contract_terms WHERE trade_date < CAST(? AS DATE)", [cfg["source_start"]]).fetchone()[0]
        checks.append(["no_records_before_source_start", total, early])
        head, summary = _rows(con, """SELECT ticker, instrument_type, year(trade_date) AS year, count(*) AS records, min(trade_date) AS first_date, max(trade_date) AS last_date,
                                             count(*) FILTER (WHERE lot_size IS NULL) AS null_lot_size, count(*) FILTER (WHERE lot_size <= 0) AS nonpositive_lot_size
                                      FROM stg.contract_terms GROUP BY ALL ORDER BY ALL""")
        tables = {"CT01_import_summary": (head, summary),
                  "CT02_lot_size_history": (list(history[0]) if history else ["ticker"], [list(h.values()) for h in history]), **_reports(con)}
        for name, (h, rows) in tables.items():
            _write(out / f"{name}.csv", h, rows)
        _write(out / "CT08_checks.csv", ["check_name", "n_checked", "n_violations"], checks)
        bad = [c for c in checks if c[2]]
        if bad:
            raise ContractTermsError(f"checks failed, import rolled back: {bad} (see {out / 'CT08_checks.csv'})")
        fingerprint = con.execute(f"SELECT CAST(bit_xor(hash({', '.join(KEY + TERMS)})) AS VARCHAR) FROM stg.contract_terms").fetchone()[0]
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ContractTermsError("the source file changed during the import (is another process writing to candL?); run again")
    result = dict(run_id=run_id, source_records=incoming, stored_before=stored, inserted=total - stored, stored_after=total)
    (out / "manifest.json").write_text(json.dumps(dict(
        result, source_path=str(source), source_bytes=after.st_size, source_mtime_ns=after.st_mtime_ns, rows_fingerprint=fingerprint,
        research_database=str(settings.research_db_path), config_md5=md5(settings.root / "config" / "contract_terms.yaml"),
        code_version=code_version(settings.root), duckdb=duckdb.__version__), indent=2), encoding="utf-8")
    return dict(result, checks=len(checks), out_dir=str(out))
