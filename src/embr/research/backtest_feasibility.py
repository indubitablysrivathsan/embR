"""Phase 3 gate: can a fixed-strike ATM straddle with a same-expiry futures hedge be marked from entry to expiry? Coverage only, no P&L.

Entry: the first session with calendar DTE in [target-window, target]. Strike: listed strike nearest the futures close at entry (tie: lower),
then held fixed; a missing leg rejects the cycle and never moves the strike. Flags describe quality and do not reject.
"""
from __future__ import annotations

import datetime as dt
import json
from collections import Counter

import duckdb
import yaml

from ..config import Settings
from .variance_pilot_eligibility import _write
from .variance_spread_final import code_version, md5

STAGES = ["expiry_within_data", "entry_session", "futures_close_at_entry", "atm_both_legs_listed", "unique_contract_identity", "entry_closes_positive",
          "entry_volume_positive", "daily_option_marks", "daily_futures_marks", "settlement_index_close"]
FLAGS = ["n_sessions", "zero_volume_leg_days", "unchanged_close_zero_volume_leg_days", "missing_settlement_leg_days", "next_session_both_legs_traded",
         "raw_expiries_on_path", "lot_sizes_on_path"]
COLS = ["ticker", "maturity_role", "dte_target", "expiry", "entry_date", "forward", "strike", "first_failed_stage"] + FLAGS


def load_config(settings: Settings) -> dict:
    with open(settings.root / "config" / "backtest_feasibility.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _table(con, schema: str, name: str) -> bool:
    return bool(con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = ? AND table_name = ?", [schema, name]).fetchone()[0])


def _path(con, ticker: str, expiry: dt.date, strike: float, start: dt.date, lots: bool) -> list[tuple]:
    """(trade_date, option_type, instrument_key, close, volume, settlement_price, raw_expiry, lot_size) for both legs."""
    lot = "c.lot_size" if lots else "NULL"
    join = "LEFT JOIN stg.instrument_contract_daily c ON c.instrument_key = o.instrument_key AND CAST(c.trade_date AS DATE) = o.trade_date" if lots else ""
    return con.execute(f"""SELECT o.trade_date, o.option_type, o.instrument_key, o.close, o.volume, o.settlement_price, o.expiry, {lot}
                           FROM main.opt_eod_normalised o {join}
                           WHERE o.ticker = ? AND o.normalised_expiry = ? AND o.strike = ? AND o.trade_date BETWEEN ? AND ? ORDER BY ALL""",
                       [ticker, expiry, strike, start, expiry]).fetchall()


def audit_cycles(con, settings: Settings, cfg: dict) -> tuple[list[dict], dict]:
    sp = settings.sql_params(["primary"])
    call, put = sp["call_code"], sp["put_code"]
    lots = _table(con, "stg", "instrument_contract_daily")
    sessions = [r[0] for r in con.execute("SELECT CAST(trade_date AS DATE) FROM res.va_calendar ORDER BY 1").fetchall()]
    records, paths = [], {}
    for ticker in cfg["tickers"]:
        index = {r[0] for r in con.execute("SELECT CAST(trade_date AS DATE) FROM canon.idx_eod WHERE ticker = ? AND close > 0", [ticker]).fetchall()}
        first_opt = con.execute("SELECT min(trade_date) FROM main.opt_eod_normalised WHERE ticker = ?", [ticker]).fetchone()[0]
        if not index or first_opt is None:
            continue
        expiries = [r[0] for r in con.execute("SELECT DISTINCT CAST(current_expiry AS DATE) FROM main.monthly_expiry_windows WHERE ticker = ? ORDER BY 1", [ticker]).fetchall()]
        futures = {}
        for d, x, close in con.execute("SELECT trade_date, normalised_expiry, close FROM main.fut_eod_normalised WHERE ticker = ?", [ticker]).fetchall():
            futures.setdefault((d, x), []).append(close)
        mark = lambda d, x: len(futures.get((d, x), [])) == 1 and (futures[(d, x)][0] or 0) > 0
        for role, targets in cfg["dte_targets"].items():
            for target in targets:
                for expiry in (e for e in expiries if e >= first_opt):
                    rec = dict.fromkeys(COLS)
                    rec.update(ticker=ticker, maturity_role=role, dte_target=int(target), expiry=str(expiry))
                    records.append(rec)

                    def fail(stage, rec=rec):
                        rec["first_failed_stage"] = stage

                    if expiry > max(index):
                        fail("expiry_within_data")
                        continue
                    entry = next((d for d in sessions if int(target) - int(cfg["entry_window_days"]) <= (expiry - d).days <= int(target)), None)
                    if entry is None or entry < first_opt:
                        fail("entry_session")
                        continue
                    rec["entry_date"] = str(entry)
                    if not mark(entry, expiry):
                        fail("futures_close_at_entry")
                        continue
                    F = rec["forward"] = futures[(entry, expiry)][0]
                    hit = con.execute("""SELECT strike FROM main.opt_eod_normalised WHERE ticker = ? AND normalised_expiry = ? AND trade_date = ?
                                         ORDER BY abs(strike - ?), strike LIMIT 1""", [ticker, expiry, entry, F]).fetchone()
                    if hit is None:
                        fail("atm_both_legs_listed")
                        continue
                    rec["strike"] = hit[0]
                    rows = _path(con, ticker, expiry, hit[0], entry, lots)
                    by = {}
                    for r in rows:
                        by.setdefault((r[0], r[1]), []).append(r)
                    days = [d for d in sessions if entry <= d <= expiry]
                    at = [by.get((entry, k)) for k in (call, put)]
                    if not all(at):
                        fail("atm_both_legs_listed")
                        continue
                    paths[(ticker, role, int(target), str(expiry))] = rows
                    traded = lambda d: all(len(by.get((d, k), [])) == 1 and (by[(d, k)][0][3] or 0) > 0 and (by[(d, k)][0][4] or 0) > 0 for k in (call, put))
                    zero = [r for r in rows if not (r[4] or 0) > 0]
                    previous = {(r[0], r[1]): r[3] for r in rows}
                    position = {d: i for i, d in enumerate(days)}
                    stale = sum(position.get(r[0], 0) > 0 and previous.get((days[position[r[0]] - 1], r[1])) == r[3] for r in zero)
                    rec.update(n_sessions=len(days), zero_volume_leg_days=len(zero), unchanged_close_zero_volume_leg_days=stale,
                               missing_settlement_leg_days=sum(r[5] is None for r in rows), next_session_both_legs_traded=len(days) > 1 and traded(days[1]),
                               raw_expiries_on_path=len({r[6] for r in rows}), lot_sizes_on_path="|".join(sorted({str(r[7]) for r in rows if r[7] is not None})))
                    checks = [("unique_contract_identity", all(len(v) == 1 for v in by.values()) and all(len({r[2] for r in rows if r[1] == k}) == 1 for k in (call, put))),
                              ("entry_closes_positive", all((v[0][3] or 0) > 0 for v in at)),
                              ("entry_volume_positive", all((v[0][4] or 0) > 0 for v in at)),
                              ("daily_option_marks", all(len(by.get((d, k), [])) == 1 and (by[(d, k)][0][3] or 0) > 0 for d in days for k in (call, put))),
                              ("daily_futures_marks", all(mark(d, expiry) for d in days)),
                              ("settlement_index_close", expiry in index)]
                    fail(next((name for name, ok in checks if not ok), None))
    availability = dict(lot_size_table=lots, lot_size_first=None, lot_size_last=None, bid_ask_quotes=False)
    if lots:
        a, b = con.execute("SELECT min(CAST(trade_date AS DATE)), max(CAST(trade_date AS DATE)) FROM stg.instrument_contract_daily WHERE lot_size IS NOT NULL").fetchone()
        availability.update(lot_size_first=str(a) if a else None, lot_size_last=str(b) if b else None)
    return records, dict(availability=availability, paths=paths)


def waterfall(records: list[dict]) -> list[list]:
    out = []
    for key in sorted({(r["ticker"], r["maturity_role"], r["dte_target"]) for r in records}):
        g = [r for r in records if (r["ticker"], r["maturity_role"], r["dte_target"]) == key]
        lost = Counter(r["first_failed_stage"] for r in g if r["first_failed_stage"])
        remaining = len(g)
        for n, stage in enumerate(STAGES, 1):
            remaining -= lost[stage]
            out.append([*key, n, stage, lost[stage], remaining])
    return out


def verdict(records: list[dict], availability: dict, cfg: dict) -> dict:
    """Never a pass: either blocked by missing data, or ready for a person to review."""
    passing = [r for r in records if not r["first_failed_stage"]]
    blockers = [f"reference data not supplied: {k}" for k, v in cfg["reference_data"].items() if not v]
    without_lot = sum(not r["lot_sizes_on_path"] for r in passing)
    if without_lot:
        blockers.append(f"lot size missing for {without_lot} of {len(passing)} otherwise complete paths")
    blockers.append("no bid/ask quotes and no timestamps: a close-based signal cannot be executed at that close")
    if not passing:
        blockers.append("no cycle passes the mark coverage waterfall")
    status = "BLOCKED" if any(not v for v in cfg["reference_data"].values()) or without_lot or not passing else "READY_FOR_HUMAN_REVIEW"
    return dict(verdict=status, pnl_permitted=False, passing_paths=len(passing), candidate_paths=len(records), blockers=blockers)


def run(con: duckdb.DuckDBPyConnection, settings: Settings) -> dict:
    cfg = load_config(settings)
    records, extra = audit_cycles(con, settings, cfg)
    out = settings.path("audit_dir") / "backtest_feasibility"
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").unlink(missing_ok=True)
    reasons = Counter((r["ticker"], r["maturity_role"], r["dte_target"], r["first_failed_stage"]) for r in records if r["first_failed_stage"])
    sample = []
    for key in sorted({(r["ticker"], r["maturity_role"], r["dte_target"]) for r in records}):
        for label, want in (("passing", True), ("rejected", False)):
            g = [r for r in records if (r["ticker"], r["maturity_role"], r["dte_target"]) == key and (not r["first_failed_stage"]) == want
                 and (*key, r["expiry"]) in extra["paths"]]
            n = int(cfg["sample_paths"])
            picks = sorted({round(i * (len(g) - 1) / max(n - 1, 1)) for i in range(n)}) if g else []
            sample += [[*key, g[i]["expiry"], label, g[i]["first_failed_stage"], g[i]["strike"], *row] for i in picks for row in extra["paths"][(*key, g[i]["expiry"])]]
    tables = {
        "BF01_cycles": (COLS, [[r[c] for c in COLS] for r in records]),
        "BF02_waterfall": (["ticker", "maturity_role", "dte_target", "stage_number", "stage", "removed", "remaining"], waterfall(records)),
        "BF03_rejections": (["ticker", "maturity_role", "dte_target", "reason", "n"], [[*k, n] for k, n in sorted(reasons.items())]),
        "BF04_sample_paths": (["ticker", "maturity_role", "dte_target", "expiry", "sample", "first_failed_stage", "strike", "trade_date", "option_type", "instrument_key",
                               "close", "volume", "settlement_price", "raw_expiry", "lot_size"], sample),
    }
    for name, (head, rows) in tables.items():
        _write(out / f"{name}.csv", head, rows)
    result = verdict(records, extra["availability"], cfg)
    (out / "verdict.json").write_text(json.dumps(dict(result, availability=extra["availability"]), indent=2), encoding="utf-8")
    names = sorted([f"{n}.csv" for n in tables] + ["verdict.json"])
    _write(out / "BF_fingerprint.csv", ["file", "md5"], [[n, md5(out / n)] for n in names])
    (out / "manifest.json").write_text(json.dumps(dict(methodology_version=cfg["methodology_version"], config_md5=md5(settings.root / "config" / "backtest_feasibility.yaml"),
                                                       code_version=code_version(settings.root), output_fingerprint=md5(out / "BF_fingerprint.csv")), indent=2), encoding="utf-8")
    return dict(out_dir=str(out), verdict=result["verdict"], passing_paths=result["passing_paths"], candidate_paths=result["candidate_paths"])
