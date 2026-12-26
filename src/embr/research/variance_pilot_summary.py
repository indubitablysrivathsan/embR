"""Generated draft of the pilot's observations (no hand-typed numbers). Conclusions are deliberately NOT written here."""
from __future__ import annotations

import csv
from pathlib import Path


def _read(out_dir: Path, name: str):
    p = out_dir / f"{name}.csv"
    if not p.exists():
        return None
    with open(p, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _f(x):
    return float(x) if x not in ("", None) else None


def _n(x, nd=2):
    v = _f(x)
    return "n/a" if v is None else f"{v:.{nd}f}"


def _p(x, nd=1):
    v = _f(x)
    return "n/a" if v is None else f"{100 * v:.{nd}f}%"


def _t(headers, rows):
    return "\n".join(["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


def _lo(r):
    return " (low sample)" if r.get("low_sample") == "True" else ""


def write_pilot_draft(out_dir: Path, run_id: str, cfg: dict) -> Path:
    L = [f"# Model-free variance estimator pilot: generated observations (run {run_id})", "",
         "> **Pilot, not production methodology and not an India VIX replication.** Everything below is generated from the CSVs in this folder and describes what the estimator produced. "
         "It contains **observations only**: whether the estimates are accurate, economically usable, or suitable for a volatility risk premium is not established here. "
         "Volume thresholds are sensitivity scenarios; none is preferred. Groups marked *low sample* carry no evidential weight.", ""]
    st = _read(out_dir, "VP_status_summary") or []
    L += ["## 1. Coverage and validity (base rate)", ""]
    L += [_t(["ticker", "role", "min volume", "chains", "ok", "ok share", "invalid input", "insufficient data", "mathematical", "ok with warnings"],
             [[r["ticker"], r["maturity_role"], r["volume_threshold"], r["n_chains"] + _lo(r), r["n_ok"], _p(r["ok_share"]), r["n_invalid_input"], r["n_insufficient_data"],
               r["n_mathematical"], r["n_ok_with_warnings"]] for r in st if r["rate_scenario"] == "base"]), ""]
    fs = _read(out_dir, "VP_failure_summary") or []
    L += ["## 2. Failure reasons (base rate)", "", _t(["ticker", "role", "min volume", "class", "reason", "chains", "share of group"],
         [[r["ticker"], r["maturity_role"], r["volume_threshold"], r["failure_class"], r["failure_reason"], r["n_chains"], _p(r["share_of_group_chains"])] for r in fs]) if fs else "No failures.", ""]
    ls = _read(out_dir, "VP_liquidity_sensitivity") or []
    pairs = {("0", "1"), ("1", "10"), ("10", "100"), ("100", "1000"), ("0", "1000")}
    L += ["## 3. Liquidity sensitivity (iv_b - iv_a, vol points, chains ok at both)", "",
          _t(["ticker", "role", "DTE", "a", "b", "ok at a", "ok at both", "ok at a, failed at b", "median diff", "p05 / p95 diff", "p99 abs diff", "median var ratio"],
             [[r["ticker"], r["maturity_role"], r["dte_group"], r["thr_a"], r["thr_b"], r["n_ok_a"], r["n_ok_both"] + _lo(r), r["n_ok_a_failed_b"], _n(r["median_diff_vol_pts"]),
               f"{_n(r['p05_diff_vol_pts'])} / {_n(r['p95_diff_vol_pts'])}", _n(r["p99_abs_diff_vol_pts"]), _n(r["median_variance_ratio_b_over_a"], 3)]
              for r in ls if (r["thr_a"].split(".")[0], r["thr_b"].split(".")[0]) in pairs]), ""]
    rs = _read(out_dir, "VP_rate_sensitivity") or []
    L += ["## 4. Rate sensitivity (|iv - iv_base|, vol points)", "", _t(["ticker", "role", "min volume", "rate", "chains", "median", "p95", "max"],
         [[r["ticker"], r["maturity_role"], r["volume_threshold"], r["rate_scenario"], r["n_ok_both"] + _lo(r), _n(r["median_abs_diff_vol_pts"], 3), _n(r["p95_abs_diff_vol_pts"], 3),
           _n(r["max_abs_diff_vol_pts"], 3)] for r in rs]), ""]
    fd = _read(out_dir, "VP_forward_diagnostic") or []
    L += ["## 5. Futures forward versus parity-implied forward (baseline stays futures)", "", _t(["ticker", "role", "min volume", "chains", "signed median bps", "abs median bps", "abs p95 bps", "median iv diff (parity - futures), vol pts", "p95 abs iv diff"],
         [[r["ticker"], r["maturity_role"], r["volume_threshold"], r["n_with_parity_forward"] + _lo(r), _n(r["signed_median_diff_bps"]), _n(r["abs_median_diff_bps"]), _n(r["abs_p95_diff_bps"]),
           _n(r["median_iv_diff_vol_pts"], 3), _n(r["p95_abs_iv_diff_vol_pts"], 3)] for r in fd]), ""]
    tr = _read(out_dir, "VP_truncation_sensitivity") or []
    L += ["## 6. Dependence on the wings (share of the strip sum from strikes beyond 5% / 10% of the forward)", "", _t(["ticker", "role", "DTE", "min volume", "ok", "beyond 5% median / p95", "beyond 10% median / p95", "lowest put", "highest call"],
         [[r["ticker"], r["maturity_role"], r["dte_group"], r["volume_threshold"], r["n_ok"] + _lo(r), f"{_p(r['share_beyond_5pct_median'])} / {_p(r['share_beyond_5pct_p95'])}",
           f"{_p(r['share_beyond_10pct_median'])} / {_p(r['share_beyond_10pct_p95'])}", _p(r["put_lowest_moneyness_median"]), _p(r["call_highest_moneyness_median"])] for r in tr]), ""]
    sb = _read(out_dir, "VP_stability") or []
    L += [f"## 7. Day-to-day stability (same expiry, consecutive sessions, threshold {cfg['vp_stability_threshold']})", "", _t(["ticker", "role", "DTE", "changes", "median abs (vol pts)", "p95", "p99", "max", ">5 pts", ">10 pts"],
         [[r["ticker"], r["maturity_role"], r["dte_group"], r["n_changes"] + _lo(r), _n(r["median_abs_change_vol_pts"]), _n(r["p95_abs_change_vol_pts"]), _n(r["p99_abs_change_vol_pts"]),
           _n(r["max_abs_change_vol_pts"]), r["n_over_5_vol_pts"], r["n_over_10_vol_pts"]] for r in sb]), ""]
    cx = _read(out_dir, "VP_iv_context")
    if cx is not None:
        L += ["## 8. Context: model-free iv minus near-ATM Black-76 iv (frozen baseline, where it covers the contract)", "", _t(["ticker", "role", "min volume", "chains", "median diff (vol pts)", "p05 / p95", "median ratio"],
             [[r["ticker"], r["maturity_role"], r["volume_threshold"], r["n_chains"] + _lo(r), _n(r["median_model_free_minus_atm_vol_pts"]), f"{_n(r['p05_vol_pts'])} / {_n(r['p95_vol_pts'])}", _n(r["median_ratio"], 3)] for r in cx]), ""]
    wr = _read(out_dir, "VP_warning_summary") or []
    L += ["## 9. Quality warnings on successful chains (base rate; shares of ok chains)", "", _t(["ticker", "role", "min volume", "warning", "chains", "share"],
         [[r["ticker"], r["maturity_role"], r["volume_threshold"], r["warning"], r["n_chains"], _p(r["share"])] for r in wr if r["status"] == "ok"]), ""]
    ov = _read(out_dir, "VPX_policy_overview")
    if ov:
        L += ["## 10. K0 / wing liquidity policy comparison (policy b versus policy a, base rate; paired differences on the common sample only)", "",
              "Comparability: eligible = all chains in the group; ok a / ok b = successes under each policy; common = successes under both; gained / lost = ok only under b / only under a. "
              "A paired difference says nothing about chains that fail under one policy.", "",
              _t(["a", "b", "ticker", "role", "min volume", "eligible", "ok a", "ok b", "common", "gained", "lost", "median iv diff (vol pts)", "median abs diff", "p95 abs diff", "median var ratio"],
                 [[r["policy_a"], r["policy_b"], r["ticker"], r["maturity_role"], r["volume_threshold"], r["n_eligible"], r["n_ok_a"], r["n_ok_b"], r["n_common"] + _lo(r), r["n_gained"], r["n_lost"],
                   _n(r["median_iv_diff_vol_pts"]), _n(r["median_abs_iv_diff_vol_pts"]), _n(r["p95_abs_iv_diff_vol_pts"]), _n(r["median_variance_ratio_b_over_a"], 3)] for r in ov]), ""]
    tt = _read(out_dir, "VPX_policy_transitions")
    if tt:
        agg = {}
        for r in tt:
            k = (r["policy"], r["baseline_status"], r["baseline_reason"] or "-", r["policy_status"], r["policy_reason"] or "-")
            agg[k] = agg.get(k, 0) + int(r["n_chains"])
        L += ["### Outcome transitions, baseline to each policy (all tickers, roles and thresholds)", "", _t(["policy", "baseline", "baseline reason", "policy", "policy reason", "chains"],
             [list(k) + [v] for k, v in sorted(agg.items(), key=lambda kv: (kv[0][0], -kv[1]))]), ""]
    sl = _read(out_dir, "VPX_single_leg_k0")
    if sl:
        L += ["### Single-leg K0 (k0_any_leg, tested separately)", "", _t(["ticker", "role", "min volume", "single-leg ok", "baseline also ok", "gained vs baseline", "median iv diff", "p95 abs diff"],
             [[r["ticker"], r["maturity_role"], r["volume_threshold"], r["n_single_leg_ok"], r["n_baseline_ok_too"] + _lo(r), r["n_gained_vs_baseline"], _n(r["median_iv_diff_vol_pts"]), _n(r["p95_abs_iv_diff_vol_pts"])] for r in sl]), ""]
    zv = _read(out_dir, "VPX_zero_volume_effect")
    if zv:
        L += ["## 11. Zero-volume strikes at threshold 0 and the effect of removing them (threshold 1 minus 0, baseline, common sample)", "", _t(["ticker", "role", "DTE", "ok at 0", "common", "lost at 1", "zero-volume strikes median / p95", "strip share from zero-volume strikes median / p95", "median iv diff", "median var ratio"],
             [[r["ticker"], r["maturity_role"], r["dte_group"], r["n_ok_at_0"], r["n_common"] + _lo(r), r["n_lost_at_1"], f"{_n(r['zero_volume_strikes_median'], 0)} / {_n(r['zero_volume_strikes_p95'], 0)}",
               f"{_p(r['strip_share_zero_volume_median'])} / {_p(r['strip_share_zero_volume_p95'])}", _n(r["median_iv_diff_1_minus_0_vol_pts"]), _n(r["median_variance_ratio_1_over_0"], 3)] for r in zv]), ""]
    gs = _read(out_dir, "VPX_gap_summary")
    if gs:
        L += ["## 12. Strike gaps of successful strips (baseline policy): units, percent of forward and multiples of the normal listed interval", "", _t(["ticker", "role", "DTE", "min volume", "ok", "normal interval", "max gap median / p95 (units)", "max gap % of F median / p95", "multiple median / p95 / max", "share with a gap above normal", "strip share from gap-widened intervals median / p95"],
             [[r["ticker"], r["maturity_role"], r["dte_group"], r["volume_threshold"], r["n_ok"] + _lo(r), _n(r["normal_interval_median"], 1), f"{_n(r['max_gap_median'], 0)} / {_n(r['max_gap_p95'], 0)}",
               f"{_p(r['max_gap_pct_median'], 2)} / {_p(r['max_gap_pct_p95'], 2)}", f"{_n(r['max_gap_multiple_median'])} / {_n(r['max_gap_multiple_p95'])} / {_n(r['max_gap_multiple_max'])}",
               _p(r["share_with_gap_above_normal"], 0), f"{_p(r['gap_excess_strip_share_median'])} / {_p(r['gap_excess_strip_share_p95'])}"] for r in gs if r["k0_policy"] == "baseline"]), ""]
    ge = _read(out_dir, "VPX_gap_effect")
    if ge:
        L += ["### Do large gaps change the estimate? Paired differences between thresholds, bucketed by the stricter strip's gap multiple (buckets are reporting categories)", "", _t(["ticker", "role", "DTE", "a", "b", "gap bucket (b)", "common", "median iv diff", "p95 abs diff", "median var ratio", "median gap-excess strip share"],
             [[r["ticker"], r["maturity_role"], r["dte_group"], r["thr_a"], r["thr_b"], r["gap_bucket_b"], r["n_common"] + _lo(r), _n(r["median_iv_diff_vol_pts"]), _n(r["p95_abs_iv_diff_vol_pts"]),
               _n(r["median_variance_ratio_b_over_a"], 3), _p(r["median_gap_excess_strip_share_b"])] for r in ge if r["thr_a"] in ("1.0", "10.0") and r["thr_b"] in ("10.0", "100.0")]), ""]
    vs = _read(out_dir, "VP_verification_summary")
    if vs:
        L += ["## 13. Independent numerical verification", "", _t(["check", "checked", "violations", "passed"], [[r["check_name"], r["n_checked"], r["n_violations"], r["passed"]] for r in vs]), ""]
    L += ["## 14. Questions for the reviewer (conclusions are not drawn here)", "",
          "- Which tickers, maturity roles and DTE groups produce successful estimates at each threshold, and how fast does validity decay as the filter tightens?",
          "- Do estimates move materially between thresholds, and is the movement concentrated in wing-dependent chains (section 6)?",
          "- Are day-to-day changes (section 7) interpretable as volatility news, or do they look like strip artefacts (gaps, stale wings, forward mismatches)?",
          "- Is the futures forward adequate, or do chains with a large parity difference behave differently?",
          "- Which failure reasons are structural data limits, and which warrant a methodological change (not made here)?", "",
          "## 15. Standing limitations", "",
          "- Premium is the option close, not a bid/ask mid; far-OTM closes may be stale even when priced.",
          "- Strike neighbours are the included strikes: gaps enlarge dK and are not interpolated; truncation is not corrected.",
          "- T uses calendar days / 365 with observation and settlement both at 15:30; trading-session DTE is a diagnostic. Expiry-day observations fail (T = 0).",
          "- Scheduled (unobserved) sessions affect only the session DTE diagnostic and the audit selection, not T; chains with `scheduled_sessions_in_dte` are flagged.",
          "- No constant-maturity interpolation, no realised variance, no variance risk premium: later stages.", ""]
    path = out_dir / "VP_FINDINGS_DRAFT.md"
    path.write_text("\n".join(L), encoding="utf-8")
    return path
