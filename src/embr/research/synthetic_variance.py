"""Phase 1: one synthetic short-variance exposure per expiry, from the frozen variance-spread sample. Reads CSVs only.

The payoff is a research construct, notional * (IV - RV). It is not a variance swap price, a trade or a return on capital.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math

import duckdb
import numpy as np
import yaml

from ..config import Settings
from ..db import load_blocks
from ..stats import dependence as dep
from . import variance_spread_final as fin
from .variance_pilot_eligibility import _write
from .variance_pilot_review import PilotReviewError
from .variance_spread import CALENDAR_FILE, spread_dir
from .variance_spread_review import expiry_units, read_sample

ORDER = [("NIFTY", "current", "primary"), ("BANKNIFTY", "current", "secondary"), ("NIFTY", "next", "secondary"), ("BANKNIFTY", "next", "experimental")]
TRADE_COLS = ["ticker", "maturity_role", "dte_target", "normalised_expiry", "entry_date", "dte_calendar_days", "implied_variance", "status",
              "realised_variance", "payoff", "cumulative_payoff", "overlaps_previous"]
SUMMARY_COLS = ["ticker", "maturity_role", "dte_target", "population", "is_primary", "n_cycles", "n_no_entry", "n_unsettled", "n_trades", "mean_payoff", "median_payoff",
                "positive_fraction", "min_payoff", "p05_payoff", "expected_shortfall", "cumulative_payoff", "max_drawdown", "n_overlapping"]


def load_config(settings: Settings) -> dict:
    with open(settings.root / "config" / "synthetic_variance.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def select_entry(rows: list[dict], target: int, window: int) -> dict | None:
    """rows: one ticker, role and expiry. The first date (time order) that is implied-eligible with DTE in [target-window, target].
    Uses only entry-date fields, so it never depends on later dates or on whether the outcome can be computed."""
    for r in sorted(rows, key=lambda r: r["trade_date"]):
        if str(r["implied_eligible"]) == "True" and target - window <= int(r["dte_calendar_days"]) <= target:
            return r
    return None


def build_trades(sample: list[dict], calendar: dict, cfg: dict) -> tuple[list[dict], dict]:
    """(trades, {(ticker, role, target): (cycles, cycles without an entry)}). calendar: {ticker: every upstream expiry}."""
    trades, coverage = [], {}
    notional, window = float(cfg["variance_notional"]), int(cfg["entry_window_days"])
    for ticker, role, _ in ORDER:
        by = {}
        for r in sample:
            if r["ticker"] == ticker and r["maturity_role"] == role:
                by.setdefault(r["normalised_expiry"], []).append(r)
        if not by:
            continue
        cycles = sorted(e for e in calendar[ticker] if min(by) <= e <= max(by))
        for target in cfg["dte_targets"][role]:
            total, last_expiry, missed = 0.0, None, 0
            for expiry in cycles:
                r = select_entry(by.get(expiry, []), int(target), window)
                if r is None:
                    missed += 1
                    continue
                settled = r["status"] == "OK"
                payoff = notional * (r["implied_variance"] - r["realised_variance_annualised"]) if settled else None
                total += payoff or 0.0
                trades.append(dict(ticker=ticker, maturity_role=role, dte_target=int(target), normalised_expiry=expiry, entry_date=r["trade_date"],
                                   dte_calendar_days=int(r["dte_calendar_days"]), implied_variance=r["implied_variance"],
                                   status="SETTLED" if settled else r["rv_status"], realised_variance=r["realised_variance_annualised"] if settled else None,
                                   payoff=payoff, cumulative_payoff=total if settled else None,
                                   overlaps_previous=last_expiry is not None and r["trade_date"] < last_expiry))
                last_expiry = expiry
            coverage[(ticker, role, int(target))] = (len(cycles), missed)
    return trades, coverage


def summarise(trades: list[dict], coverage: dict, cfg: dict) -> list[list]:
    out = []
    p = cfg["primary"]
    population = {(t, r): pop for t, r, pop in ORDER}
    for (ticker, role, target), (cycles, missed) in coverage.items():
        mine = [t for t in trades if (t["ticker"], t["maturity_role"], t["dte_target"]) == (ticker, role, target)]
        x = np.array([t["payoff"] for t in mine if t["payoff"] is not None], float)
        head = [ticker, role, target, population[(ticker, role)], (ticker, role, target) == (p["ticker"], p["maturity_role"], p["dte_target"]),
                cycles, missed, len(mine) - x.size, x.size]
        if not x.size:
            out.append(head + [None] * (len(SUMMARY_COLS) - len(head)))
            continue
        big = x.size >= int(cfg["tail"]["min_n"])
        worst = np.sort(x)[: math.ceil(float(cfg["tail"]["fraction"]) * x.size)]
        path = np.concatenate([[0.0], np.cumsum(x)])
        out.append(head + [float(x.mean()), float(np.median(x)), float((x > 0).mean()), float(x.min()), float(np.quantile(x, 0.05)) if big else None,
                           float(worst.mean()) if big else None, float(x.sum()), float((np.maximum.accumulate(path) - path).max()),
                           sum(t["overlaps_previous"] for t in mine)])
    return out


def uncertainty(trades: list[dict], calendar: dict, cfg: dict) -> list[list]:
    """Moving block bootstrap over consecutive expiry cycles (cycles without a trade stay empty units)."""
    b, out = cfg["bootstrap"], []
    for key in sorted({(t["ticker"], t["maturity_role"], t["dte_target"]) for t in trades}):
        rows = [t for t in trades if (t["ticker"], t["maturity_role"], t["dte_target"]) == key and t["payoff"] is not None]
        if not rows:
            continue
        idx, n_units = expiry_units(rows, calendar[key[0]])
        for length in b["block_lengths"]:
            res = dep.block_bootstrap([r["payoff"] for r in rows], idx, n_units, np.ones(len(rows)), length=int(length), replications=int(b["replications"]),
                                      confidence=float(b["confidence_level"]), seed=int(b["seed"]), label="synthetic|" + "|".join(map(str, key)),
                                      min_effective_blocks=float(b["min_effective_blocks"]))
            for stat in ("mean", "median", "positive_pct"):
                s = res["stats"][stat]
                out.append([*key, length, stat, s["estimate"], s["lower"], s["upper"], res["effective_blocks"], res["status"]])
    return out


def require_freeze(folder, cfg: dict) -> None:
    accepted = cfg.get("accepted_freeze_fingerprint")
    if not accepted:
        raise PilotReviewError("variance-spread freeze not accepted: set accepted_freeze_fingerprint after the real-data review")
    path = folder / "publication" / "manifest.json"
    if not path.is_file():
        raise PilotReviewError(f"{path} not found: finalisation has not passed")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["output_fingerprint"] != accepted or manifest["source_run_id"] != cfg["source_run_id"]:
        raise PilotReviewError("publication manifest differs from the accepted freeze")
    if hashlib.md5((folder / "VSR_fingerprint.csv").read_bytes()).hexdigest() != manifest["source_fingerprint"]:
        raise PilotReviewError("variance-spread outputs changed after finalisation")
    fin.verify_inputs(folder)


def reconcile(out, folder, cfg: dict) -> list[list]:
    """Independent SQL reselection and recomputation from the sample CSV."""
    targets = ", ".join(f"('{role}', {int(t)})" for role, ts in cfg["dte_targets"].items() for t in ts)
    con = duckdb.connect()
    checks = []
    for block in load_blocks("10_synthetic_variance/10_reconcile.sql"):
        sql = block.sql.replace("{{targets}}", targets).replace("{{window}}", str(int(cfg["entry_window_days"]))).replace("{{notional}}", str(float(cfg["variance_notional"])))
        for token, path in (("SAMPLE", folder / "VSR02_observation_sample.csv"), ("TRADES", out / "SV01_trades.csv"), ("SUMMARY", out / "SV02_summary.csv")):
            sql = sql.replace(f"'{token}'", f"'{path.as_posix()}'")
        checks.append(list(con.execute(sql).fetchone()))
    con.close()
    return checks


def run(settings: Settings) -> dict:
    cfg = load_config(settings)
    run_id = cfg["source_run_id"]
    folder = spread_dir(settings, run_id)
    out = settings.path("audit_dir") / f"synthetic_variance_{run_id}"
    (out / "manifest.json").unlink(missing_ok=True)
    require_freeze(folder, cfg)
    sample = read_sample(folder / "VSR02_observation_sample.csv")
    calendar = {}
    with open(folder / CALENDAR_FILE, newline="", encoding="utf-8") as fh:
        for c in csv.DictReader(fh):
            calendar.setdefault(c["ticker"], set()).add(c["expiry"])
    trades, coverage = build_trades(sample, calendar, cfg)
    spread = []
    for ticker, role, _ in ORDER:
        x = [r["variance_spread"] for r in sample if r["ticker"] == ticker and r["maturity_role"] == role and r["status"] == "OK"]
        if x:
            spread.append([ticker, role, "daily_observation_weighted_statistical_spread", len(x), float(np.mean(x)), float(np.median(x))])
    summary = summarise(trades, coverage, cfg)
    spread += [[r[0], r[1], f"one_trade_per_expiry_dte{r[2]}", r[8], r[9], r[10]] for r in summary]
    years = []
    for key in sorted({(t["ticker"], t["maturity_role"], t["dte_target"], t["normalised_expiry"][:4]) for t in trades}):
        x = [t["payoff"] for t in trades if (t["ticker"], t["maturity_role"], t["dte_target"], t["normalised_expiry"][:4]) == key and t["payoff"] is not None]
        if x:
            years.append([*key, len(x), float(np.sum(x)), float(np.mean(x)), float(np.min(x)), sum(v > 0 for v in x) / len(x)])
    tables = {
        "SV01_trades": (TRADE_COLS, [[t[c] for c in TRADE_COLS] for t in trades]),
        "SV02_summary": (SUMMARY_COLS, summary),
        "SV03_uncertainty": (["ticker", "maturity_role", "dte_target", "block_length_cycles", "statistic", "estimate", "lower", "upper", "effective_blocks", "status"],
                             uncertainty(trades, calendar, cfg)),
        "SV04_by_expiry_year": (["ticker", "maturity_role", "dte_target", "expiry_year", "n", "sum_payoff", "mean_payoff", "min_payoff", "positive_fraction"], years),
        "SV05_statistical_vs_exposure": (["ticker", "maturity_role", "estimand", "n", "mean", "median"], spread),
    }
    out.mkdir(parents=True, exist_ok=True)
    for name, (head, rows) in tables.items():
        _write(out / f"{name}.csv", head, rows)
    checks = reconcile(out, folder, cfg)
    _write(out / "SV06_sql_checks.csv", ["check_name", "n_checked", "n_violations"], checks)
    bad = [c for c in checks if c[2] or not c[1]]
    if bad:
        raise PilotReviewError(f"SQL reconciliation failed: {bad}")
    names = sorted([f"{n}.csv" for n in tables] + ["SV06_sql_checks.csv"])
    _write(out / "SV_fingerprint.csv", ["file", "md5"], [[n, fin.md5(out / n)] for n in names])
    manifest = dict(methodology_version=cfg["methodology_version"], source_run_id=run_id, accepted_freeze_fingerprint=cfg["accepted_freeze_fingerprint"],
                    config_md5=fin.md5(settings.root / "config" / "synthetic_variance.yaml"), code_version=fin.code_version(settings.root),
                    output_fingerprint=fin.md5(out / "SV_fingerprint.csv"))
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return {"out_dir": str(out), "trades": len(trades), "sql_checks": len(checks)}
