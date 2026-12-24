"""Mechanical draft of the historical findings, generated from the audit CSVs (no numbers typed by hand).

Writes ``FINDINGS_DRAFT.md`` next to the CSVs. It reports what the strike coverage looks like across cycles and flags thin samples. It makes no
claim that a model-free variance estimator is valid: coverage is necessary, not sufficient (quote quality, synchronicity and the estimator itself
are separate questions).
"""
from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

MIN_CYCLES_FOR_DISTRIBUTION = 10   # fewer adequately sampled cycles than this: the cell is marked as low sample


def _read(out_dir: Path, name: str) -> list[dict]:
    with open(out_dir / f"{name}.csv", newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _f(x):
    return float(x) if x not in ("", None) else None


def _pct(x, nd=1):
    v = _f(x)
    return "n/a" if v is None else f"{100 * v:.{nd}f}%"


def _num(x, nd=1):
    v = _f(x)
    return "n/a" if v is None else f"{v:.{nd}f}"


def _table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def _flag(n_adequate):
    return " (low sample)" if int(n_adequate) < MIN_CYCLES_FOR_DISTRIBUTION else ""


def write_findings_draft(out_dir: Path, run_id: str) -> Path:
    inv, strip, band = _read(out_dir, "H_cycle_inventory"), _read(out_dir, "H_historical_strip_summary"), _read(out_dir, "H_historical_band_coverage")
    weak, role_cmp = _read(out_dir, "H_weakest_cycles"), _read(out_dir, "H_role_comparison")
    tick_cmp, sel = _read(out_dir, "H_ticker_comparison"), _read(out_dir, "A_selection_summary")
    tickers = sorted({r["ticker"] for r in inv})
    L = [f"# Historical variance-strip feasibility: automatic draft (run {run_id})", "",
         "> Generated mechanically from the CSVs in this folder. It describes strike coverage, truncation, gaps and liquidity sensitivity across monthly expiry cycles. "
         "It makes **no claim** that a model-free variance estimator is valid. Cells with fewer than "
         f"{MIN_CYCLES_FOR_DISTRIBUTION} adequately sampled cycles are marked *low sample*; cycle cells use at least `va_min_chains_cycle` chains.", ""]

    L += ["## 1. Cycles covered", ""]
    rows = []
    for t in tickers:
        c = [r for r in inv if r["ticker"] == t]
        rows.append([t, len(c), c[0]["cycle_current_expiry"], c[-1]["cycle_current_expiry"], sum(int(r["n_chains"]) for r in c),
                     sum(int(r["n_observations"]) for r in c), sum(r["phase2_absent"] == "True" for r in c), sum(r["phase3_absent"] == "True" for r in c),
                     sum(r["next_maturity_not_in_windows"] == "True" for r in c)])
    L += [_table(["ticker", "cycles", "first cycle", "last cycle", "chains", "observations", "cycles w/o next-maturity chains",
                  "cycles w/o own-cycle phase", "cycles w/o next expiry in windows"], rows), ""]
    excl = defaultdict(int)
    for r in sel:
        if r["selected"] == "False":
            excl[r["exclusion_reason"] or "none"] += int(r["n_obs"])
    L += ["Observations excluded from the audit universe (preserved in `res.va_obs_all`): " + (", ".join(f"{k}: {v:,}" for k, v in sorted(excl.items())) or "none") + ".", ""]

    L += ["## 2. Strike counts across cycles (adequately sampled cycles; medians of cycle medians, with the weakest cycle)", ""]
    for t in tickers:
        rows = [[r["maturity_role"], r["dte_group"], r["volume_threshold"], r["n_cycles_adequate"] + "/" + r["n_cycles_total"], r["n_chains"],
                 f"{_num(r['cycles_puts_median_p10'])} / {_num(r['cycles_puts_median_median'])} / {_num(r['cycles_puts_median_worst'])}",
                 f"{_num(r['cycles_calls_median_p10'])} / {_num(r['cycles_calls_median_median'])} / {_num(r['cycles_calls_median_worst'])}",
                 f"{_pct(r['cycles_two_sided_worst'], 0)} / {_pct(r['cycles_two_sided_median'], 0)}" + _flag(r["n_cycles_adequate"])]
                for r in strip if r["ticker"] == t]
        L += [f"### {t}", "", _table(["role", "DTE group", "min volume", "cycles adequate/total", "chains", "OTM puts p10/median/worst",
                                       "OTM calls p10/median/worst", "two-sided share worst/median"], rows), ""]

    L += ["## 3. Band coverage: median cycle share of chains whose strip reaches +/- band on both sides (share of cycles with >= 90% in brackets)", ""]
    bands = sorted({_f(r["band"]) for r in band})
    for t in tickers:
        for role in ("current", "next"):
            cells = defaultdict(dict)
            for r in band:
                if r["ticker"] == t and r["maturity_role"] == role:
                    cells[(r["dte_group"], r["volume_threshold"])][_f(r["band"])] = r
            rows = []
            for (g, thr), by in sorted(cells.items(), key=lambda kv: (kv[0][0], int(kv[0][1]))):
                na = next(iter(by.values()))["n_cycles_adequate"]
                rows.append([g, thr, na + _flag(na)] + [f"{_pct(by[b]['cycle_share_median'], 0)} ({_pct(by[b]['share_of_cycles_ge_90pct_covered'], 0)})" if b in by else "" for b in bands])
            L += [f"### {t}, {role} maturity", "", _table(["DTE group", "min volume", "adequate cycles"] + [f"+/-{int(100 * b)}%" for b in bands], rows), ""]

    L += ["## 4. Truncation: where the qualifying strip stops (cross-cycle medians; the worst cycle in brackets)", ""]
    for t in tickers:
        rows = [[r["maturity_role"], r["dte_group"], r["volume_threshold"], _pct(r["cycles_put_lowest_moneyness_median"]) + f" ({_pct(r['cycles_put_lowest_moneyness_worst'])})",
                 _pct(r["cycles_call_highest_moneyness_median"]) + f" ({_pct(r['cycles_call_highest_moneyness_worst'])})", r["n_cycles_adequate"] + _flag(r["n_cycles_adequate"])]
                for r in strip if r["ticker"] == t]
        L += [f"### {t}", "", _table(["role", "DTE group", "min volume", "lowest OTM put vs forward", "highest OTM call vs forward", "adequate cycles"], rows), ""]

    L += ["## 5. Gaps between adjacent qualifying strikes (fraction of forward)", ""]
    for t in tickers:
        rows = [[r["maturity_role"], r["dte_group"], r["volume_threshold"], _pct(r["cycles_max_gap_median"], 2), _pct(r["cycles_max_gap_p90"], 2), _pct(r["cycles_max_gap_p95_worst"], 2)]
                for r in strip if r["ticker"] == t]
        L += [f"### {t}", "", _table(["role", "DTE group", "min volume", "cross-cycle median of cycle median max-gap", "p90 across cycles", "worst cycle p95"], rows), ""]

    L += ["## 6. Weakest cycles (rank 1 per cell, band coverage)", ""]
    rows = [[r["ticker"], r["maturity_role"], r["dte_group"], r["volume_threshold"], _pct(r["band"], 0), r["cycle_current_expiry"], _pct(r["share_covering"], 0), r["n_chains"]]
            for r in weak if r["rank_from_worst"] == "1" and _f(r["share_covering"]) is not None and _f(r["share_covering"]) < 0.5]
    L += [_table(["ticker", "role", "DTE group", "min volume", "band", "weakest cycle", "share covered", "chains"], rows) if rows else "No cell has a worst cycle below 50% coverage.", ""]

    L += ["## 7. Differences between maturities and between tickers", ""]
    d = [_f(r["next_minus_current"]) for r in role_cmp if _f(r["next_minus_current"]) is not None]
    L += [f"Next-maturity minus current-maturity band coverage (cross-cycle median shares), over {len(d)} comparable cells: "
          + (f"median difference {100 * sorted(d)[len(d) // 2]:+.1f} points, range {100 * min(d):+.1f} to {100 * max(d):+.1f}." if d else "no comparable cells."), ""]
    d2 = [_f(r["a_minus_b"]) for r in tick_cmp if _f(r["a_minus_b"]) is not None]
    L += [f"Ticker difference ({tick_cmp[0]['ticker_a']} minus {tick_cmp[0]['ticker_b']}), over {len(d2)} cells: "
          + (f"median {100 * sorted(d2)[len(d2) // 2]:+.1f} points, range {100 * min(d2):+.1f} to {100 * max(d2):+.1f}." if d2 else "no comparable cells.") if tick_cmp else "single ticker.", ""]

    L += ["## 8. Reading rules and limitations", "",
          "- Volume thresholds (0, 1, 10, 100, 1000) are sensitivity diagnostics, not eligibility rules. Volume units are those of the source field.",
          "- Coverage is necessary, not sufficient: it says nothing about price synchronicity, stale quotes inside a strip, or estimator error from discretisation and truncation.",
          "- A chain belongs to exactly one cycle; 'next' role = contract expiring at the following monthly expiry. The own-cycle phase of a next maturity is the following cycle's current role.",
          "- Scheduled sessions (after the last observed date) rest on the declared NSE holiday list; check `A_scheduled_session_dependence`.",
          "- Cells flagged low sample must not be read as evidence; pooled shares can hide weak cycles, so use the cycle minima and `H_weakest_cycles`.", ""]
    path = out_dir / "FINDINGS_DRAFT.md"
    path.write_text("\n".join(L), encoding="utf-8")
    return path
