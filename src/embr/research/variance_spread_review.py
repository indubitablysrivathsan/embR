"""Stages B-I from VSR02_observation_sample.csv only (no database). Descriptive summaries and dependence-aware inference.

Ticker and maturity role are never pooled. "eligible" groups are status OK observations.
"""
from __future__ import annotations

import csv
import hashlib
import math
from collections import Counter, defaultdict

import numpy as np

from ..config import Settings
from ..stats import dependence as dep
from .variance_pilot_eligibility import _write
from .variance_pilot_review import PilotReviewError
from .variance_spread import CALENDAR_FILE, load_config, spread_dir

NUM = ["dte_calendar_days", "maturity_years", "implied_variance", "implied_volatility", "realised_variance_annualised", "realised_volatility", "n_observed_returns",
       "variance_spread", "volatility_spread", "max_gap_multiple", "gap_excess_share", "spread_r05", "spread_r07", "spread_vol1", "spread_vol10", "spread_vol100"]
K = ["ticker", "maturity_role"]
DESC = ["n", "n_expiries", "mean_iv", "mean_rv", "mean_spread", "median_spread", "sd_spread", "iqr_spread", "p05_spread", "p95_spread", "min_spread", "max_spread",
        "positive_pct", "negative_pct", "zero_pct", "mean_vol_spread", "median_vol_spread", "skewness", "excess_kurtosis"]
BOOT = ["series", "scope", "statistic", "estimate", "se", "lower", "upper", "status", "n", "n_units", "n_units_with_data", "effective_blocks", "block_length",
        "successful_replications", "seed"]


def read_sample(path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        for c in NUM:
            r[c] = float(r[c]) if r[c] != "" else None
    return rows


def describe(rows, min_group: int) -> list:
    s = np.array([r["variance_spread"] for r in rows], float)
    n = s.size
    if not n:
        return [0, 0] + [None] * (len(DESC) - 2)
    big = n >= min_group
    q = lambda p: float(np.quantile(s, p)) if big else None
    mean, sd = float(s.mean()), float(s.std(ddof=1)) if n > 1 else None
    m2 = float(((s - mean) ** 2).mean())
    vol = [r["volatility_spread"] for r in rows]
    return [n, len({r["normalised_expiry"] for r in rows}), float(np.mean([r["implied_variance"] for r in rows])), float(np.mean([r["realised_variance_annualised"] for r in rows])),
            mean, float(np.median(s)), sd, q(0.75) - q(0.25) if big else None, q(0.05), q(0.95), float(s.min()), float(s.max()),
            float(100 * (s > 0).mean()), float(100 * (s < 0).mean()), float(100 * (s == 0).mean()), float(np.mean(vol)), float(np.median(vol)),
            float(((s - mean) ** 3).mean() / m2 ** 1.5) if big and m2 > 0 else None, float(((s - mean) ** 4).mean() / m2 ** 2 - 3) if big and m2 > 0 else None]


def group(rows, *cols):
    g = defaultdict(list)
    for r in rows:
        g[tuple(r[c] for c in cols)].append(r)
    return sorted(g.items())


def months_between(first: str, last: str) -> list[str]:
    y, m = int(first[:4]), int(first[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= last[:7]:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def calendar_units(rows):
    months = months_between(min(r["trade_date"] for r in rows), max(r["trade_date"] for r in rows))
    pos = {m: i for i, m in enumerate(months)}
    return [pos[r["trade_date"][:7]] for r in rows], len(months)


def expiry_units(rows, calendar=None):
    """Consecutive expiry cycles from the first to the last expiry in rows. calendar: every expiry of the series, so that a cycle
    with no usable row stays an EMPTY unit and blocks do not bridge it. Without it, only the rows' own expiries are units."""
    own = {r["normalised_expiry"] for r in rows}
    exp = sorted(own | {e for e in calendar or () if min(own) <= e <= max(own)})
    pos = {e: i for i, e in enumerate(exp)}
    return [pos[r["normalised_expiry"]] for r in rows], len(exp)


def boot_rows(cfg, series, scope, rows, lengths, units=calendar_units, value="variance_spread", calendar=None):
    b = cfg["bootstrap"]
    out = []
    values = [r[value] for r in rows]
    idx, n_units = (units(rows, calendar) if calendar else units(rows)) if rows else ([], 0)
    weights = dep.expiry_weights([r["normalised_expiry"] for r in rows]) if rows else []
    for length in lengths:
        res = dep.block_bootstrap(values, idx, n_units, weights, length=int(length), replications=int(b["replications"]), confidence=float(b["confidence_level"]),
                                  seed=int(b["seed"]), label=f"{series}|{scope}|{units.__name__}", min_effective_blocks=float(b["min_effective_blocks"]))
        for stat in dep.STATS:
            s = res["stats"].get(stat, {})
            out.append([series, scope, stat, s.get("estimate"), s.get("se"), s.get("lower"), s.get("upper")] + [res[k] for k in BOOT[7:]])
    return out


def paired(rows, a: tuple, b: tuple, key: list[str]):
    """Pairs of status-OK rows from filters a and b (column, value pairs) matched on key. Returns (difference rows, n_only_a, n_only_b)."""
    pick = lambda f: {tuple(r[k] for k in key): r for r in rows if r["status"] == "OK" and all(r[c] == v for c, v in f)}
    x, y = pick(a), pick(b)
    both = sorted(set(x) & set(y))
    diff = [dict(trade_date=x[k]["trade_date"], normalised_expiry=x[k]["normalised_expiry"], difference=x[k]["variance_spread"] - y[k]["variance_spread"]) for k in both]
    return diff, len(set(x) - set(y)), len(set(y) - set(x))


def tables_from(rows: list[dict], cfg: dict, calendar: dict) -> dict:
    """calendar: {ticker: every upstream monthly expiry}."""
    mg = int(cfg["min_group_size"])
    ok = [r for r in rows if r["status"] == "OK"]
    have = [r for r in rows if r["variance_spread"] is not None]
    t: dict[str, tuple[list, list]] = {}

    def summary(name, dim):
        t[name] = (K + ["sample", dim] + DESC, [[*k, *describe(g, mg)] for k, g in group(ok, *K, "sample", dim)])

    overall = [[*k[:2], "eligibility", "eligible" if k[2] == "True" else "excluded", *describe(g, mg)] for k, g in group(have, *K, "implied_eligible")]
    overall += [[*k, "ALL", "eligible", *describe(g, mg)] for k, g in group(ok, *K)]
    overall += [[*k[:2], "expiry_year", k[2], *describe(g, mg)] for k, g in group(ok, *K, "expiry_year")]
    t["VSR03_descriptive_summary"] = (K + ["dimension", "value"] + DESC, sorted(overall, key=lambda r: [str(x) for x in r[:4]]))
    summary("VSR04_yearly_summary", "year")
    summary("VSR06_dte_summary", "dte_group")
    regime = []
    for dim in ("regime", "period"):
        regime += [[*k[:2], dim, k[2], *describe(g, mg)] for k, g in group(ok, *K, dim)]
    regime += [[*k, "period", "non_covid_outside_configured_stress", *describe([r for r in g if r["period"] == "outside_stress_periods"], mg)] for k, g in group(ok, *K)]
    t["VSR05_regime_summary"] = (K + ["dimension", "value"] + DESC, regime)

    expiry = []
    for k, g in group(ok, *K, "normalised_expiry"):
        s = [r["variance_spread"] for r in g]
        d = [r["dte_calendar_days"] for r in g]
        expiry.append([*k, len(g), min(r["trade_date"] for r in g), max(r["trade_date"] for r in g), float(np.mean(s)), float(np.median(s)),
                       float(np.std(s, ddof=1)) if len(s) > 1 else None, 100 * sum(x > 0 for x in s) / len(s), float(np.mean([r["implied_variance"] for r in g])),
                       float(np.mean([r["realised_variance_annualised"] for r in g])), float(np.mean(d)), max(d)])
    t["VSR07_expiry_level_summary"] = (K + ["normalised_expiry", "n", "first_trade_date", "last_trade_date", "mean_spread", "median_spread", "sd_spread", "positive_pct",
                                            "mean_iv", "mean_rv", "mean_dte_days", "max_dte_days"], expiry)
    weighted = []
    for k, g in group(ok, *K):
        s = np.array([r["variance_spread"] for r in g])
        per = [float(np.mean([r["variance_spread"] for r in e])) for _, e in group(g, "normalised_expiry")]
        cut = max(1, int(round(0.01 * s.size)))
        o = np.sort(s)
        weighted.append([*k, s.size, len(per), float(s.mean()), float(np.mean(per)), float(np.mean(per)) - float(s.mean()), 100 * float((s > 0).mean()),
                         100 * float(np.mean(np.array(per) > 0)), float(o[cut:-cut].mean()) if s.size > 2 * cut else None,
                         float(o[10:].mean()) if s.size > 10 else None, float(o[:-10].mean()) if s.size > 10 else None])
    t["VSR08_weighted_vs_equal_expiry"] = (K + ["n", "n_expiries", "obs_weighted_mean", "equal_expiry_mean", "difference", "obs_positive_pct", "expiry_mean_positive_pct",
                                               "sensitivity_trim_1pct_each_side_mean", "sensitivity_mean_without_10_most_negative",
                                               "sensitivity_mean_without_10_most_positive"], weighted)

    b = cfg["bootstrap"]
    cal, exp = [], []
    for k, g in group(ok, *K):
        name = "/".join(k)
        cal += boot_rows(cfg, name, "ALL", g, b["calendar_block_lengths"])
        exp += boot_rows(cfg, name, "ALL", g, b["expiry_block_lengths"], expiry_units,
                         calendar=calendar[k[0]])
    for dim in ("year", "expiry_year", "regime", "period"):
        for k, g in group(ok, *K, dim):
            cal += boot_rows(cfg, "/".join(k[:2]), f"{dim}={k[2]}", g, b["calendar_block_lengths"][:2])
    t["VSR09_calendar_block_bootstrap"] = (BOOT, cal)
    t["VSR10_expiry_block_bootstrap"] = (BOOT, exp)

    hac = []
    for k, g in group(ok, *K):
        g = sorted(g, key=lambda r: r["trade_date"])
        x = np.array([r["variance_spread"] for r in g])
        for rule, lag in (("max_return_horizon", int(max(r["n_observed_returns"] for r in g))), ("newey_west_automatic", dep.automatic_lag(x.size))):
            enough = x.size >= int(cfg["hac"]["min_n"]) and x.size > 2 * lag
            se = dep.newey_west(x, lag) if enough else None
            hac.append([*k, "one_row_per_trade_date_ordered", rule, lag, x.size, float(x.mean()), se, None if se is None else float(x.mean()) - 1.959963984540054 * se,
                        None if se is None else float(x.mean()) + 1.959963984540054 * se, "ok" if enough else "insufficient_n"])
    t["VSR11_hac_inference"] = (K + ["series", "lag_rule", "lag", "n", "mean_spread", "se", "lower_95", "upper_95", "status"], hac)

    non = []
    for k, g in group(ok, *K):
        for offset in cfg["nonoverlap"]["start_offsets"]:
            chosen = [g[i] for i in dep.non_overlapping([r["trade_date"] for r in g], [r["normalised_expiry"] for r in g], int(offset))]
            d = describe(chosen, mg)
            for row in boot_rows(cfg, "/".join(k), f"offset={offset}", chosen, cfg["nonoverlap"]["block_lengths"], expiry_units):
                if row[2] in ("mean", "median", "positive_pct"):
                    non.append(row + [d[0], len(g)])
    t["VSR12_nonoverlapping_sensitivity"] = (BOOT + ["n_selected", "n_full_sample"], non)

    def compare(name, pairs, key):
        out = []
        for label, a, c in pairs:
            diff, only_a, only_b = paired(rows, a, c, key)
            for row in boot_rows(cfg, label, "A_minus_B", diff, b["calendar_block_lengths"], value="difference"):
                out.append(row + [only_a, only_b])
        t[name] = (BOOT + ["n_only_a", "n_only_b"], out)

    sel = lambda tk, role: [("ticker", tk), ("maturity_role", role)]
    compare("VSR13_paired_maturity_comparison", [(f"{x} current-next", sel(x, "current"), sel(x, "next")) for x in ("BANKNIFTY", "NIFTY")], ["trade_date"])
    compare("VSR14_paired_index_comparison", [("current NIFTY-BANKNIFTY", sel("NIFTY", "current"), sel("BANKNIFTY", "current")),
                                              ("next NIFTY-BANKNIFTY (experimental)", sel("NIFTY", "next"), sel("BANKNIFTY", "next"))], ["trade_date"])

    select = []
    for k, g in group(rows, *K):
        scopes = [("ALL", g)] + [(f"{d}={v}", [r for r in g if r[d] == v]) for d in ("regime", "period") for v in sorted({r[d] for r in g})]
        for scope, s in scopes:
            count = Counter(r["classification"] for r in s)
            positive = sum(n for c, n in count.items() if c != "nonpositive_maturity")
            for label, part in (("eligible", [r for r in s if r["classification"] == "eligible_ok"]), ("ineligible_computable", [r for r in s if r["classification"] == "ineligible_computable"])):
                stat = lambda c, f: float(f([r[c] for r in part])) if part else None
                select.append([*k, scope, "group", label, len(part), len({r["normalised_expiry"] for r in part}), count["eligible_ok"] / positive if positive else None,
                               count["estimator_failed"], count["rv_incomplete"], count["nonpositive_maturity"], stat("realised_variance_annualised", np.mean),
                               stat("realised_variance_annualised", np.median), stat("implied_variance", np.mean), stat("implied_variance", np.median),
                               stat("variance_spread", np.mean), stat("variance_spread", np.median), None, None])
            for thr in (1, 10, 100):
                part = [r for r in s if r[f"spread_vol{thr}"] is not None]
                common = [r for r in part if r["spread_vol10"] is not None]
                v = [r[f"spread_vol{thr}"] for r in part]
                select.append([*k, scope, "volume_scenario", f"volume>={thr}", len(part), len({r["normalised_expiry"] for r in part}), None, None, None, None, None, None, None, None,
                               float(np.mean(v)) if v else None, float(np.median(v)) if v else None, len(common),
                               float(np.mean([r[f"spread_vol{thr}"] - r["spread_vol10"] for r in common])) if common else None])
    t["VSR15_eligibility_selection"] = (K + ["scope", "kind", "label", "n", "n_expiries", "final_sample_rate", "n_estimator_failed", "n_rv_incomplete", "n_nonpositive_maturity",
                                             "mean_rv", "median_rv", "mean_iv", "median_iv", "mean_spread", "median_spread", "n_matched_to_volume10",
                                             "mean_difference_from_volume10"], select)
    rate = []
    for k, g in group(ok, *K):
        base = np.array([r["variance_spread"] for r in g])
        for label, col in (("5pct", "spread_r05"), ("6pct", "variance_spread"), ("7pct", "spread_r07")):
            x = np.array([r[col] for r in g])
            rate.append([*k, label, x.size, float(x.mean()), float(np.median(x)), 100 * float((x > 0).mean()), float(x.mean() - base.mean()), float(np.abs(x - base).max())])
    t["VSR16_rate_sensitivity"] = (K + ["rate", "n_matched", "mean_spread", "median_spread", "positive_pct", "mean_difference_from_6pct", "max_abs_difference"], rate)

    cols = K + ["trade_date", "normalised_expiry", "dte_calendar_days", "implied_variance", "realised_variance_annualised", "variance_spread", "volatility_spread",
                "max_gap_multiple", "gap_excess_share", "warnings", "regime", "period"]
    extreme = []
    for _, g in group(ok, *K):
        ordered = sorted(g, key=lambda r: (r["variance_spread"], r["trade_date"], r["normalised_expiry"]))
        n = int(cfg["extreme_n"])
        for side, pick in (("most_negative", [r for r in ordered[:n] if r["variance_spread"] < 0]), ("most_positive", [r for r in ordered[::-1][:n] if r["variance_spread"] > 0])):
            extreme += [[side, i] + [r[c] for c in cols] for i, r in enumerate(pick, 1)]
    t["VSR17_extreme_spreads"] = (["side", "rank"] + cols, extreme)

    w, step = int(cfg["rolling"]["window_months"]), int(cfg["rolling"]["step_months"])
    rolling = []
    for k, g in group(ok, *K):
        months = months_between(min(r["trade_date"] for r in g), max(r["trade_date"] for r in g))
        ends = list(range(w - 1, len(months), step))
        if ends and ends[-1] != len(months) - 1:          # the latest months must appear: add a final window ending at the last month
            ends.append(len(months) - 1)
        for end in ends:
            for kind, first in (("rolling", months[end - w + 1]), ("expanding", months[0])):
                part = [r for r in g if first <= r["trade_date"][:7] <= months[end]]
                rolling.append([*k, kind, first, months[end], *describe(part, mg)])
    t["VSR18_rolling_summary"] = (K + ["window", "first_month", "last_month"] + DESC, rolling)
    return t


def warnings_table(tables: dict) -> list[list]:
    out = [["all", "overlap", "Daily observations share expiries and return windows; n is not a count of independent observations."],
           ["all", "expiry_aggregation", "Neighbouring expiry horizons can still overlap; one row per expiry is not independence."],
           ["next", "population", "NIFTY next is conditional and BANKNIFTY next is experimental."],
           ["all", "multiple_comparisons", "Many intervals are reported and none are adjusted for multiplicity."],
           ["VSR12_nonoverlapping_sensitivity", "diagnostic_only", "Greedy offsets select largely the same rows; their intervals are not independent evidence."]]
    for name in ("VSR09_calendar_block_bootstrap", "VSR10_expiry_block_bootstrap", "VSR12_nonoverlapping_sensitivity", "VSR13_paired_maturity_comparison",
                 "VSR14_paired_index_comparison"):
        head, data = tables[name]
        seen = sorted({(r[0], r[1], r[head.index("block_length")], r[head.index("status")]) for r in data if r[head.index("status")] != "ok"})
        out += [[name, status, f"{series} {scope} block_length={length}: no interval reported"] for series, scope, length, status in seen]
    return out


def review(settings: Settings, run_id: str) -> dict:
    cfg = load_config(settings)
    out = spread_dir(settings, run_id)
    source = out / "VSR02_observation_sample.csv"
    if not source.is_file():
        raise PilotReviewError(f"{source} not found: run scripts/build_variance_spread_review.py first")
    if not (out / CALENDAR_FILE).is_file():
        raise PilotReviewError(f"{out / CALENDAR_FILE} not found: run scripts/build_variance_spread_review.py first")
    rows = read_sample(source)
    calendar = defaultdict(set)
    with open(out / CALENDAR_FILE, newline="", encoding="utf-8") as fh:
        for c in csv.DictReader(fh):
            calendar[c["ticker"]].add(c["expiry"])
    tables = tables_from(rows, cfg, calendar)
    tables["VSR19_inference_warnings"] = (["table", "kind", "detail"], warnings_table(tables))
    ok = sum(r["status"] == "OK" for r in rows)
    accounted = sum(r["sample"] in ("primary", "conditional", "experimental") for r in rows)
    checks = [["observations=sum_of_classifications", len(rows), sum(Counter(r["classification"] for r in rows).values())],
              ["status_OK=primary+conditional+experimental", ok, accounted],
              ["status_OK=expiry_level_rows_total", ok, sum(r[3] for r in tables["VSR07_expiry_level_summary"][1])],
              ["status_OK=descriptive_ALL_total", ok, sum(r[4] for r in tables["VSR03_descriptive_summary"][1] if r[2] == "ALL")]]
    tables["VSR20_reconciliation"] = (["check_name", "expected", "actual", "passed"], [[n, a, b, a == b] for n, a, b in checks])
    ragged = [name for name, (head, data) in tables.items() if any(len(r) != len(head) for r in data)]
    if ragged:
        raise PilotReviewError(f"internal error: rows do not match the header in {ragged}")
    for name, (head, data) in tables.items():
        _write(out / f"{name}.csv", head, data)
    names = sorted([f"{n}.csv" for n in tables] + ["VSR01_sample_reconciliation.csv", "VSR02_observation_sample.csv", CALENDAR_FILE])
    _write(out / "VSR_fingerprint.csv", ["file", "md5"], [[n, hashlib.md5((out / n).read_bytes()).hexdigest()] for n in names])
    if any(a != b for _, a, b in checks):
        raise PilotReviewError("reconciliation failed, see VSR20_reconciliation.csv")
    return {"out_dir": str(out), "observations": len(rows), "successful": ok, "files": len(names) + 1}
