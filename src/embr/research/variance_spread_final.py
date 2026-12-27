"""Finalisation layer: reads the frozen sample and review outputs; adds audits and publication tables. No estimator or eligibility change."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import platform
import subprocess
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from importlib.metadata import version

import duckdb
import numpy as np
import yaml

from ..config import Settings
from ..db import load_blocks
from ..stats import dependence as dep
from .variance_final_eligibility import build_chains, load_policy
from .variance_pilot_eligibility import _write
from .variance_pilot_review import PilotReviewError, check_run_matches_tables
from .variance_pilot_stress import trailing_vol
from .variance_spread import load_config as load_review_config
from .variance_spread import spread_dir
from .variance_spread_review import group, read_sample

K = ["ticker", "maturity_role"]
ORDER = ["NIFTY/current", "BANKNIFTY/current", "NIFTY/next", "BANKNIFTY/next"]
STAGES = ["candidate_positive_maturity", "valid_futures_forward", "valid_option_chain", "valid_k0", "k0_call_positive_and_traded", "k0_put_positive_and_traded",
          "otm_wing_liquidity", "positive_finite_implied_variance", "complete_realised_horizon", "final_sample"]
ESTIMATOR_STAGE = {"invalid_forward": "valid_futures_forward", "duplicate_contract": "valid_option_chain", "duplicate_or_invalid_strikes": "valid_option_chain",
                   "array_length_mismatch": "valid_option_chain", "invalid_rate": "valid_option_chain", "no_strike_at_or_below_forward": "valid_k0",
                   "missing_put_wing": "otm_wing_liquidity", "missing_call_wing": "otm_wing_liquidity", "insufficient_strike_count": "otm_wing_liquidity",
                   "nonfinite_variance": "positive_finite_implied_variance", "nonpositive_variance": "positive_finite_implied_variance"}


def load_config(settings: Settings) -> dict:
    with open(settings.root / "config" / "variance_spread_final.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _csv(path) -> list[dict]:
    if not path.is_file():
        raise PilotReviewError(f"{path} not found")
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def md5(path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def verify_inputs(folder) -> None:
    for r in _csv(folder / "VSR_fingerprint.csv"):
        if md5(folder / r["file"]) != r["md5"]:
            raise PilotReviewError(f"{r['file']} differs from VSR_fingerprint.csv: rerun the review")
    checks = _csv(folder / "VSR_sql_checks.csv")
    bad = [c for c in checks if c["n_violations"] != "0" or c["n_checked"] == "0"]
    if not checks or bad:
        raise PilotReviewError(f"SQL reconciliation is not clean ({len(bad)} failing checks): run scripts/run_variance_spread_sql.py")
    if (folder / "VSR_sql_checks.csv").stat().st_mtime < (folder / "VSR02_observation_sample.csv").stat().st_mtime:
        raise PilotReviewError("VSR_sql_checks.csv is older than the sample: rerun scripts/run_variance_spread_sql.py")


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def mean_std(v):
    return (float(np.mean(v)), float(np.std(v, ddof=1)) if len(v) > 1 else None) if v else (None, None)


# ---------------------------------------------------------------- non-overlap
def enforce(selected: list[dict]):
    """Greedy chronological thinning of one-per-expiry selections so that no return intervals overlap."""
    keep, dropped, last = [], [], None
    for r in sorted(selected, key=lambda r: (r["trade_date"], r["normalised_expiry"])):
        if last is None or r["trade_date"] >= last:
            keep.append(r)
            last = r["normalised_expiry"]
        else:
            dropped.append(r)
    return keep, dropped


def nonoverlap(ok: list[dict], cfg: dict, offsets) -> tuple[dict, list]:
    """({(ticker, role, policy, target): rows}, exclusions). Greedy offsets are diagnostics only."""
    sel, excl = {}, []
    tol = int(cfg["dte_tolerance_days"])
    for (t, role), rows in group(ok, *K):
        for off in offsets:
            sel[(t, role, f"greedy_offset_{off}", "")] = [rows[i] for i in dep.non_overlapping([r["trade_date"] for r in rows], [r["normalised_expiry"] for r in rows], int(off))]
        expiries = group(rows, "normalised_expiry")
        policies = [("fixed_dte", target) for target in cfg["dte_targets"][role]] + [("position", p) for p in cfg["positions"]]
        for kind, spec in policies:
            name = (t, role, kind, str(spec))
            picked = []
            for (expiry,), obs in expiries:
                if kind == "fixed_dte":
                    i = dep.closest_to_target([(r["trade_date"], int(r["dte_calendar_days"])) for r in obs], int(spec), tol)
                    if i is None:
                        excl.append([*name, expiry, "", "no_observation_within_tolerance"])
                        continue
                else:
                    i = dep.expiry_position([r["trade_date"] for r in obs], spec)
                picked.append(obs[i])
            keep, dropped = enforce(picked)
            excl += [[*name, r["normalised_expiry"], r["trade_date"], "overlaps_previous_selection"] for r in dropped]
            sel[name] = keep
    for name, rows in sel.items():
        if dep.horizons_overlap([(r["trade_date"], r["normalised_expiry"]) for r in rows]):
            raise PilotReviewError(f"overlapping return intervals in {name}")
    return sel, excl


def nonoverlap_tables(sel: dict, excl: list) -> dict:
    chosen, dte, summary, matrix = [], [], [], []
    for name, rows in sorted(sel.items()):
        prev = None
        for r in rows:
            chosen.append([*name, r["trade_date"], r["normalised_expiry"], r["dte_calendar_days"], r["implied_variance"], r["realised_variance_annualised"], r["variance_spread"],
                           prev, None if prev is None else _days(prev, r["trade_date"])])
            prev = r["normalised_expiry"]
        d = [r["dte_calendar_days"] for r in rows]
        gaps = [_days(a["trade_date"], b["trade_date"]) for a, b in zip(rows, rows[1:])]
        dte.append([*name, len(rows)] + ([min(d), float(np.median(d)), max(d)] if d else [None] * 3) + ([min(gaps), float(np.median(gaps)), max(gaps)] if gaps else [None] * 3))
        s = np.array([r["variance_spread"] for r in rows])
        lag1 = float(np.corrcoef(s[1:], s[:-1])[0, 1]) if s.size > 3 and s.std() > 0 else None
        m, sd = mean_std(list(s))
        summary.append([*name, s.size, len({r["normalised_expiry"] for r in rows}), m, float(np.median(s)) if s.size else None, sd,
                        float(100 * (s > 0).mean()) if s.size else None, float(s.min()) if s.size else None, float(s.max()) if s.size else None, lag1])
    by = defaultdict(list)
    for name in sorted(sel):
        by[name[:2]].append(name)
    for (t, role), names in sorted(by.items()):
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                out = [t, role, "|".join(a[2:]).strip("|"), "|".join(b[2:]).strip("|")]
                for col in ("trade_date", "normalised_expiry"):
                    x, y = {r[col] for r in sel[a]}, {r[col] for r in sel[b]}
                    out += [len(x), len(y), len(x & y), len(x & y) / len(x | y) if x | y else None]
                matrix.append(out)
    head = K + ["selection_policy", "target_dte"]
    return {
        "nonoverlap_selected_observations": (head + ["trade_date", "expiry_date", "days_to_expiry", "implied_variance", "realised_variance", "variance_spread",
                                                     "previous_selected_expiry", "calendar_gap_from_previous_expiry"], chosen),
        "nonoverlap_overlap_matrix": (K + ["policy_a", "policy_b"] + [f"{x}_{c}" for c in ("dates", "expiries") for x in ("n_a", "n_b", "n_common", "jaccard")], matrix),
        "nonoverlap_dte_distribution": (head + ["n", "dte_min", "dte_median", "dte_max", "spacing_days_min", "spacing_days_median", "spacing_days_max"], dte),
        "nonoverlap_summary": (head + ["observations", "unique_expiries", "mean_spread", "median_spread", "std_spread", "positive_pct", "minimum", "maximum",
                                       "lag1_autocorrelation"], summary),
        "nonoverlap_exclusions": (head + ["expiry_date", "trade_date", "reason"], excl),
    }


# ---------------------------------------------------------------- regimes
def classify_regimes(ok: list[dict], ex_ante: dict, cfg: dict) -> list[dict]:
    """ex_ante: {(ticker, trade_date): label}. One row per observation x classification."""
    start, end = cfg["covid_period"]
    cuts = {k: np.quantile([r["realised_variance_annualised"] for r in g], [1 / 3, 2 / 3]) for k, g in group(ok, *K)}
    out = []
    for r in ok:
        lo, hi = cuts[(r["ticker"], r["maturity_role"])]
        real = r["realised_variance_annualised"]
        d = r["trade_date"]
        for kind, label in (("ex_ante_trailing_vol_expanding", ex_ante.get((r["ticker"], d), "unknown")),
                            ("full_sample_threshold_trailing_vol", r["regime"]),
                            ("ex_post_subsequent_rv_tercile", "low_rv" if real <= lo else "mid_rv" if real <= hi else "high_rv"),
                            ("historical_period", "pre_covid" if d < start else "covid_disruption" if d <= end else "post_covid"),
                            ("calendar_year", d[:4]), ("expiry_year", r["normalised_expiry"][:4])):
            out.append(dict(r, classification_type=kind, label=label))
    return out


DEFINITIONS = [
    ["ex_ante_trailing_vol_expanding", "ex_ante", "20-session trailing volatility of same-contract futures returns ending on the trade date, ranked against cut-offs from earlier dates only", "futures closes (res.va_obs)", "no"],
    ["full_sample_threshold_trailing_vol", "ex_post", "same trailing volatility, but 70th/90th percentile cut-offs use the whole sample (label used by earlier layers)", "futures closes (res.va_obs)", "YES: thresholds"],
    ["ex_post_subsequent_rv_tercile", "ex_post", "terciles of the SUBSEQUENTLY realised variance within ticker and maturity; outcome decomposition only", "RV output", "YES: by construction"],
    ["historical_period", "ex_post", "pre_covid < covid start; covid_disruption inclusive of both boundaries; post_covid > covid end", "config/variance_spread_final.yaml", "n/a (fixed dates)"],
    ["calendar_year", "calendar", "year of trade date", "sample", "no"],
    ["expiry_year", "calendar", "year of expiry", "sample", "no"],
    ["rolling_24m", "calendar", "24 calendar months by trade date, step 6, plus a final window ending at the last month", "VSR18", "no"],
]


def regime_tables(long: list[dict]) -> dict:
    summary = []
    for (t, role, kind, label), g in group(long, *K, "classification_type", "label"):
        s = [r["variance_spread"] for r in g]
        summary.append([t, role, label, kind, min(r["trade_date"] for r in g), max(r["trade_date"] for r in g), len(g), len({r["normalised_expiry"] for r in g}),
                        float(np.mean(s)), float(np.median(s)), 100 * sum(x > 0 for x in s) / len(s), float(np.mean([r["implied_variance"] for r in g])),
                        float(np.mean([r["realised_variance_annualised"] for r in g]))])
    return {
        "regime_classification": (K + ["trade_date", "normalised_expiry", "classification_type", "regime"],
                                  [[r[c] for c in K + ["trade_date", "normalised_expiry", "classification_type", "label"]] for r in long]),
        "regime_summary": (K + ["regime", "classification_type", "start_date", "end_date", "observations", "unique_expiries", "mean_spread", "median_spread", "positive_pct",
                                "mean_implied_variance", "mean_realised_variance"], summary),
        "regime_definition_audit": (["classification_type", "timing", "definition", "source", "uses_future_information"], DEFINITIONS),
    }


# ---------------------------------------------------------------- selection waterfall, sessions
def first_failure(chain: dict, rv_status: str) -> str | None:
    """First stage a positive-maturity chain fails, in waterfall order, from stored status fields only. None = in the final sample."""
    reason = chain["failure_reason"] if chain["estimator_status"] != "ok" else None
    pos = lambda x: x is not None and x > 0
    estimator = ESTIMATOR_STAGE.get(reason)
    order = STAGES.index
    failures = [estimator] if estimator else []
    if chain["k0"] is None:
        failures.append("valid_k0")
    else:
        if not (pos(chain["call_close"]) and pos(chain["call_volume"])):
            failures.append("k0_call_positive_and_traded")
        if not (pos(chain["put_close"]) and pos(chain["put_volume"])):
            failures.append("k0_put_positive_and_traded")
    if reason and not estimator and reason not in ("no_premium_at_k0", "no_two_leg_premium_at_k0"):
        raise PilotReviewError(f"estimator failure reason {reason!r} has no waterfall stage")
    if not failures and rv_status != "OK":
        failures.append("complete_realised_horizon")
    return min(failures, key=order) if failures else None


def waterfall(chains: list[dict], rv_status: dict) -> dict:
    rows, failed = [], []
    for c in chains:
        if not c["positive_maturity"]:
            continue
        key = (c["ticker"], c["maturity_role"], c["trade_date"], c["normalised_expiry"])
        stage = first_failure(c, rv_status[key])
        period = c["period"]
        rows.append((c["ticker"], c["maturity_role"], c["trade_date"][:4], period, stage))
    out = []
    for dim, idx in (("ALL", None), ("year", 2), ("stress_period", 3)):
        g = defaultdict(list)
        for r in rows:
            g[(r[0], r[1], "ALL" if idx is None else r[idx])].append(r[4])
        for (t, role, value), stages in sorted(g.items()):
            remaining = len(stages)
            counts = Counter(s for s in stages if s)
            for n, stage in enumerate(STAGES):
                lost = counts.get(stage, 0)
                remaining -= lost
                out.append([t, role, dim, value, n + 1, stage, lost, remaining])
    return {"selection_waterfall": (K + ["dimension", "value", "stage_number", "stage", "removed_at_stage", "remaining"], out)}


def selection_diagnostics(sample: list[dict]) -> dict:
    rv = [r for r in sample if r["rv_status"] == "OK" and r["classification"] != "nonpositive_maturity" and r["realised_variance_annualised"] is not None]
    out, reasons = [], []
    for (t, role), g in group(rv, *K):
        for label, part in (("eligible", [r for r in g if r["status"] == "OK"]), ("iv_ineligible_rv_available", [r for r in g if r["status"] != "OK"]),
                            ("policy_failed_but_iv_computable", [r for r in g if r["classification"] == "ineligible_computable"])):
            v = [r["realised_variance_annualised"] for r in part]
            spread = [r["variance_spread"] for r in part if r["variance_spread"] is not None]
            q = lambda p: float(np.quantile(v, p)) if v else None
            out.append([t, role, label, len(part), float(np.mean(v)) if v else None, q(0.5), q(0.75), q(0.95), q(0.99),
                        100 * sum(r["regime"] == "stress" for r in part) / len(part) if part else None, 100 * sum(r["period"] == "covid_2020" for r in part) / len(part) if part else None,
                        float(np.mean(spread)) if spread and label != "iv_ineligible_rv_available" else None,
                        float(np.median(spread)) if spread and label != "iv_ineligible_rv_available" else None])
        reasons += [[t, role, why, n] for why, n in sorted(Counter(r["eligibility_exclusion_reason"] for r in g if r["status"] != "OK").items())]
    return {"selection_rv_comparison": (K + ["group", "n", "mean_rv", "median_rv", "p75_rv", "p95_rv", "p99_rv", "full_sample_stress_pct", "covid_pct", "mean_spread_diagnostic",
                                             "median_spread_diagnostic"], out),
            "selection_exclusion_reasons": (K + ["exclusion_reason", "n"], reasons)}


def session_audit(con, gap_days: int, sample: list[dict]) -> dict:
    index = defaultdict(set)
    for t, d in con.execute("SELECT ticker, CAST(trade_date AS DATE) FROM canon.idx_eod WHERE ticker IN ('NIFTY', 'BANKNIFTY') AND close > 0").fetchall():
        index[t].add(str(d))
    cal = [str(r[0]) for r in con.execute("SELECT CAST(trade_date AS DATE) FROM res.va_calendar ORDER BY 1").fetchall()]
    out = []
    for t, other in (("NIFTY", "BANKNIFTY"), ("BANKNIFTY", "NIFTY")):
        out += [[f"{t}_only_index_date", t, d, ""] for d in sorted(index[t] - index[other])]
        span = [d for d in cal if index[t] and min(index[t]) <= d <= max(index[t])]
        out += [["calendar_session_without_index_close", t, d, ""] for d in span if d not in index[t]]
    out += [["calendar_gap", "", b, f"{_days(a, b)} days after {a}"] for a, b in zip(cal, cal[1:]) if _days(a, b) > gap_days]
    for r in sample:
        if r["rv_status"] not in ("OK", ""):
            d = r["normalised_expiry"]
            kind = "missing_expiry_close" if d not in index[r["ticker"]] else "missing_interior_or_start" if r["rv_status"] != "NONPOSITIVE_MATURITY" else None
            if kind:
                out.append([kind, r["ticker"], r["trade_date"], f"expiry {d}; {r['rv_status']}"])
    return {"missing_session_audit": (["check_name", "ticker", "date", "detail"], out)}


# ---------------------------------------------------------------- publication tables
def publication_tables(sample, chains, folder, sel, sensitivity_rows, long, cfg) -> dict:
    primary_len = str(cfg["primary"]["block_length"])
    cal, exp, hac = _csv(folder / "VSR09_calendar_block_bootstrap.csv"), _csv(folder / "VSR10_expiry_block_bootstrap.csv"), _csv(folder / "VSR11_hac_inference.csv")
    desc = {(r["ticker"], r["maturity_role"]): r for r in _csv(folder / "VSR03_descriptive_summary.csv") if r["dimension"] == "ALL"}
    weighted = {(r["ticker"], r["maturity_role"]): r for r in _csv(folder / "VSR08_weighted_vs_equal_expiry.csv")}
    t1, t2, t3, t4 = [], [], [], []
    for name in ORDER:
        tk, role = name.split("/")
        rows = [r for r in sample if r["ticker"] == tk and r["maturity_role"] == role]
        ok = [r for r in rows if r["status"] == "OK"]
        mine = [c for c in chains if c["ticker"] == tk and c["maturity_role"] == role and c["positive_maturity"]]
        eligible = sum(c["eligible"] for c in mine)
        t1.append([tk, role, len(mine), eligible, sum(r["rv_status"] == "OK" and r["classification"] != "nonpositive_maturity" for r in rows), len(ok),
                   100 * eligible / len(mine) if mine else None, len({r["normalised_expiry"] for r in ok})])
        d = desc.get((tk, role))
        if d:
            p25, p75 = (float(np.quantile([r["variance_spread"] for r in ok], q)) for q in (0.25, 0.75))
            t2.append([tk, role, d["n"], d["n_expiries"], d["mean_iv"], d["mean_rv"], d["mean_spread"], d["median_spread"], d["sd_spread"], d["p05_spread"], p25, p75,
                       d["p95_spread"], d["positive_pct"]])
        boot = lambda data, length, stat="mean": next((r for r in data if r["series"] == name and r["scope"] == "ALL" and r["statistic"] == stat and r["block_length"] == str(length)), None)
        b = boot(cal, primary_len)
        if b:
            t3.append([tk, role, cfg["hierarchy"][name], b["n"], b["estimate"], b["lower"], b["upper"], "", b["effective_blocks"], b["status"]])
        for method, data, unit in (("calendar_block_bootstrap", cal, "months"), ("expiry_block_bootstrap", exp, "expiries")):
            for r in data:
                if r["series"] == name and r["scope"] == "ALL" and r["statistic"] in ("mean", "equal_expiry_mean"):
                    estimand = "observation_weighted_mean" if r["statistic"] == "mean" else "equal_expiry_weighted_mean (different estimand)"
                    t4.append([tk, role, method, f"block={r['block_length']} {unit}", estimand, r["estimate"], r["lower"], r["upper"], r["effective_blocks"], r["status"]])
        t4 += [[tk, role, "newey_west_hac", f"{r['lag_rule']} lag={r['lag']}", "observation_weighted_mean", r["mean_spread"], r["lower_95"], r["upper_95"], "", r["status"]]
               for r in hac if (r["ticker"], r["maturity_role"]) == (tk, role)]
        t4.append([tk, role, "point_estimate", "equal_expiry", "equal_expiry_weighted_mean (different estimand)", weighted.get((tk, role), {}).get("equal_expiry_mean"), "", "", "", "no_interval"])
    t5 = [r + ["descriptive_only_no_interval"] for r in sensitivity_rows if r[2] in ("fixed_dte", "position")]
    t6 = []
    for name in ORDER:
        tk, role = name.split("/")
        rows = [r for r in sample if r["ticker"] == tk and r["maturity_role"] == role]
        ok = [r for r in rows if r["status"] == "OK"]
        for kind, label, values in (
                [("eligibility", "eligible", [r["variance_spread"] for r in ok]),
                 ("eligibility", "excluded_but_computable", [r["variance_spread"] for r in rows if r["classification"] == "ineligible_computable"])]
                + [("wing_threshold", f"volume>={v}", [r[f"spread_vol{v}"] for r in rows if r[f"spread_vol{v}"] is not None]) for v in (1, 10, 100)]
                + [("rate", lab, [r[col] for r in ok]) for lab, col in (("5pct", "spread_r05"), ("6pct", "variance_spread"), ("7pct", "spread_r07"))]):
            t6.append([tk, role, kind, label, len(values), float(np.mean(values)) if values else None, float(np.median(values)) if values else None,
                       100 * sum(x > 0 for x in values) / len(values) if values else None])
    keep = {"calendar_year", "ex_ante_trailing_vol_expanding", "historical_period"}
    t7 = [r for r in regime_tables([x for x in long if x["classification_type"] in keep])["regime_summary"][1]]
    return {
        "table1_sample_construction": (K + ["candidate_observations", "eligible_implied_observations", "complete_realised_horizons", "final_observations", "eligibility_pct", "unique_expiries"], t1),
        "table2_descriptive_statistics": (K + ["observations", "unique_expiries", "mean_implied_variance", "mean_realised_variance", "mean_variance_spread", "median_variance_spread",
                                               "std_variance_spread", "p05", "p25", "p75", "p95", "positive_pct"], t2),
        "table3_primary_inference": (K + ["role_in_study", "observations", "mean_spread", "bootstrap_ci_lower", "bootstrap_ci_upper", "bootstrap_p_value_if_available",
                                          "effective_blocks", "status"], t3),
        "table4_robustness_inference": (K + ["method", "specification", "estimand", "estimate", "ci_lower", "ci_upper", "effective_blocks", "status"], t4),
        "table5_nonoverlap": (K + ["selection_policy", "target_dte", "observations", "unique_expiries", "mean_spread", "median_spread", "std_spread", "positive_pct", "minimum",
                                   "maximum", "lag1_autocorrelation", "inference_status"], t5),
        "table6_selection_sensitivity": (K + ["sensitivity", "specification", "n", "mean_spread", "median_spread", "positive_pct"], t6),
        "table7_annual_regime_appendix": (K + ["regime", "classification_type", "start_date", "end_date", "observations", "unique_expiries", "mean_spread", "median_spread",
                                               "positive_pct", "mean_implied_variance", "mean_realised_variance"], t7),
    }


def display(value):
    """Rounded text for reading; machine-readable CSVs keep full precision. Missing stays blank, never zero."""
    try:
        x = float(value)
    except (TypeError, ValueError):
        return "" if value is None else str(value)
    if not math.isfinite(x):
        return ""
    return str(int(x)) if x == int(x) and abs(x) >= 1 else f"{x:.4g}"


def markdown(tables: dict) -> str:
    out = ["# Publication tables (display precision). Variance in annualised decimal units."]
    for name, (head, rows) in tables.items():
        out += [f"## {name}", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        out += ["| " + " | ".join(display(v).replace("|", "/") for v in r) + " |" for r in rows]
    return "\n".join(out) + "\n"


def source_md5(root) -> str:
    h = hashlib.md5()
    for p in sorted([*(root / "src").rglob("*.py"), *(root / "sql").rglob("*.sql"), *(root / "scripts").rglob("*.py")]):
        h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


def code_version(root) -> str:
    """Commit if this is a git checkout, marked -dirty when the tree has uncommitted changes."""
    git = lambda *a: subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
    try:
        return "git:" + git("rev-parse", "HEAD") + ("-dirty" if git("status", "--porcelain") else "")
    except (OSError, subprocess.CalledProcessError):
        return "source-md5:" + source_md5(root)


def invalidate(settings: Settings, run_id: str) -> None:
    """Remove the markers of an earlier finalisation, so a run that fails at any point cannot look finalised."""
    for name in ("manifest.json", "publication_fingerprint.csv"):
        (spread_dir(settings, run_id) / "publication" / name).unlink(missing_ok=True)


def finalise(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str, figures: bool = True) -> dict:
    invalidate(settings, run_id)
    cfg, review_cfg = load_config(settings), load_review_config(settings)
    folder = spread_dir(settings, run_id)
    verify_inputs(folder)
    check_run_matches_tables(con, settings, settings.path("audit_dir") / f"variance_pilot_{run_id}")
    sample = read_sample(folder / "VSR02_observation_sample.csv")
    for r in sample:
        r["implied_eligible"] = str(r["implied_eligible"])
    ok = [r for r in sample if r["status"] == "OK"]
    pol = load_policy(settings)
    chains = [c for c in build_chains(con, settings, pol) if c["volume_threshold"] == float(pol["primary_wing_threshold"])]
    rv_status = {(r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"]): r["rv_status"] for r in sample}

    sel, excl = nonoverlap(ok, cfg["nonoverlap"], review_cfg["nonoverlap"]["start_offsets"])
    tables = nonoverlap_tables(sel, excl)

    session = {str(d): i for d, i in con.execute("SELECT trade_date, session_idx FROM res.va_calendar").fetchall()}
    dates = {i: d for d, i in session.items()}
    vol = trailing_vol([(t, session[str(d)], str(x), f) for t, d, x, f in con.execute("SELECT DISTINCT ticker, trade_date, normalised_expiry, F FROM res.va_obs").fetchall()])
    rg = cfg["regimes"]
    ex_ante = {}
    for t in {t for t, _ in vol}:
        labels = dep.expanding_regimes([(i, v) for (u, i), v in vol.items() if u == t], float(rg["elevated_quantile"]), float(rg["stress_quantile"]), int(rg["ex_ante_min_history"]))
        ex_ante.update({(t, dates[i]): v for i, v in labels.items()})
    long = classify_regimes(ok, ex_ante, rg)
    tables.update(regime_tables(long))
    tables.update(waterfall(chains, rv_status))
    tables.update(selection_diagnostics(sample))
    tables.update(session_audit(con, int(rg["large_calendar_gap_days"]), sample))
    pub = publication_tables(sample, chains, folder, sel, tables["nonoverlap_summary"][1], long, cfg)
    tables.update(pub)

    final = {(r[0], r[1]): r[7] for r in tables["selection_waterfall"][1] if r[2] == "ALL" and r[5] == "final_sample"}
    checks = [["waterfall_final_equals_status_OK", f"{t}/{role}", len(g), final.get((t, role))] for (t, role), g in group(ok, *K)]
    checks += [["waterfall_start_equals_positive_maturity", "all", sum(c["positive_maturity"] for c in chains), sum(r[7] + r[6] for r in tables["selection_waterfall"][1] if r[2] == "ALL" and r[4] == 1)]]
    checks += [["four_samples_in_table3", "all", 4, len(pub["table3_primary_inference"][1])]] if len({(r["ticker"], r["maturity_role"]) for r in ok}) == 4 else []
    out = folder / "publication"
    out.mkdir(parents=True, exist_ok=True)
    for name in ("table2_descriptive_statistics", "nonoverlap_selected_observations", "selection_waterfall"):
        _write(out / f"{name}.csv", *tables[name])
    for block in load_blocks("09_variance_spread/30_validate_publication.sql"):
        sql = block.sql
        for token, path in (("SAMPLE", folder / "VSR02_observation_sample.csv"), ("TABLE2", out / "table2_descriptive_statistics.csv"),
                            ("NONOVERLAP", out / "nonoverlap_selected_observations.csv"), ("WATERFALL", out / "selection_waterfall.csv")):
            sql = sql.replace(f"'{token}'", f"'{path.as_posix()}'")
        name, n, violations = con.execute(sql).fetchone()
        checks.append([f"sql:{name}", f"checked={n}", 0, violations if n else -1])
    tables["final_reconciliation"] = (["check_name", "scope", "expected", "actual", "passed"], [[*c, c[2] == c[3]] for c in checks])

    for name, (head, rows) in tables.items():
        _write(out / f"{name}.csv", head, rows)
    (out / "tables.md").write_text(markdown(pub), encoding="utf-8")
    names = sorted([f"{n}.csv" for n in tables] + ["tables.md"])
    if figures:
        from .variance_spread_figures import draw_all
        names += draw_all(out, sample, tables, _csv(folder / "VSR18_rolling_summary.csv"), chains)
    _write(out / "publication_fingerprint.csv", ["file", "md5"], [[n, md5(out / n)] for n in sorted(names)])
    bad = [c for c in checks if c[2] != c[3]]
    if bad:
        raise PilotReviewError(f"final reconciliation failed: {bad[:3]}")
    manifest = dict(
        dependencies={"python": platform.python_version(), **{p: version(p) for p in ("duckdb", "numpy", "scipy", "PyYAML", "matplotlib") if figures or p != "matplotlib"}},
        source_md5=source_md5(settings.root), sample_counts=dict(Counter(f"{r['ticker']}/{r['maturity_role']}" for r in ok)),
        commands=[f"python scripts/{c}.py {run_id}" for c in ("build_variance_spread_review", "review_variance_spread", "run_variance_spread_sql", "finalise_variance_spread")],
        research_run_id=f"{cfg['methodology_version']}:{run_id}", source_run_id=run_id, source_fingerprint=md5(folder / "VSR_fingerprint.csv"),
        methodology_version=cfg["methodology_version"],
        configuration_hash={p.name: md5(p) for p in sorted((settings.root / "config").glob("*.yaml"))}, code_version_or_commit=code_version(settings.root),
        random_seed=review_cfg["bootstrap"]["seed"], bootstrap_replications=review_cfg["bootstrap"]["replications"], primary_sample=cfg["primary"]["primary_sample"],
        primary_estimand=cfg["primary"]["estimand"], primary_inference_method=cfg["primary"]["method"], primary_block_length=cfg["primary"]["block_length"],
        sql_reconciliation=_csv(folder / "VSR_sql_checks.csv"), output_fingerprint=md5(out / "publication_fingerprint.csv"), generated_at=datetime.now(timezone.utc).isoformat())
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return {"out_dir": str(out), "tables_and_files": len(names) + 2, "figures": sum(n.endswith((".png", ".pdf")) for n in names)}
