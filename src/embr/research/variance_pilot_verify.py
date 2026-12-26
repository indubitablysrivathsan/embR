"""Independent numerical verification of the variance pilot.

A SECOND, deliberately different implementation (plain Python lists and dicts; it imports neither the estimator module nor numpy-based pilot code) rebuilds the
estimator from the RAW option rows in ``res.va_obs`` for a deterministic sample of real chains, every volume threshold and K0 policy (base rate), and checks
the pilot's stored results: status and failure reason, K0, ATM premium, OTM side selection (counts and the included strikes), endpoint and interior weights,
forward correction, annualised variance and implied volatility. For the representative detail chains it also compares every strike row in ``VP_strike_detail.csv``.
Any mismatch is a hard failure of the run.
"""
from __future__ import annotations

import csv
import math
from collections import defaultdict
from pathlib import Path

import duckdb
import numpy as np

from ..config import Settings


def _rel(a, b) -> float:
    if a is None or b is None or (isinstance(a, float) and math.isnan(a)) or (isinstance(b, float) and math.isnan(b)):
        return 0.0 if (a is None or (isinstance(a, float) and math.isnan(a))) and (b is None or (isinstance(b, float) and math.isnan(b))) else math.inf
    return abs(a - b) / max(abs(a), abs(b), 1e-300) if a != b else 0.0


def reconstruct(raw, F, cal_days, rate, thr, policy, basis, min_strikes, call_code, put_code):
    """raw: list of (strike, option_type, close, volume). Returns a dict describing the strip; no shared code with the pilot."""
    px = {}
    for k, t, c, v in raw:
        px[(k, t)] = (c, v)
    listed = sorted({k for k, _, _, _ in raw})

    def priced(k, t):
        c = px.get((k, t), (None, None))[0]
        return c if c is not None and not (isinstance(c, float) and math.isnan(c)) and c > 0 else None

    def vol(k, t):
        v = px.get((k, t), (None, None))[1]
        return 0.0 if v is None or (isinstance(v, float) and math.isnan(v)) else v

    def qualified(k, t):
        p = priced(k, t)
        return p if p is not None and vol(k, t) >= thr else None

    out = dict(status="failed", reason=None, k0=math.nan, q0=math.nan, n_put=0, n_call=0, points=[], dks=[], term1=math.nan, corr=math.nan, var=math.nan, iv=math.nan,
               strip_sum=math.nan)
    T = cal_days / basis if cal_days is not None and not math.isnan(cal_days) else math.nan
    if len(px) != len(raw):          # same precedence as the pilot: a duplicate contract pre-empts every other reason
        out["reason"] = "duplicate_contract"
        return out
    if F is None or math.isnan(F) or F <= 0:
        out["reason"] = "invalid_forward"
        return out
    if not (T > 0):
        out["reason"] = "nonpositive_maturity"
        return out
    below = [k for k in listed if k <= F]
    if not below:
        out["reason"] = "no_strike_at_or_below_forward"
        return out
    K0 = max(below)
    out["k0"] = K0
    if policy == "baseline":
        p0, c0 = qualified(K0, put_code), qualified(K0, call_code)
    else:
        p0, c0 = priced(K0, put_code), priced(K0, call_code)
    if policy == "k0_two_leg" and (p0 is None or c0 is None):
        out["reason"] = "no_two_leg_premium_at_k0"
        return out
    if p0 is None and c0 is None:
        out["reason"] = "no_premium_at_k0"
        return out
    q0 = (p0 + c0) / 2.0 if (p0 is not None and c0 is not None) else (p0 if p0 is not None else c0)
    out["q0"] = q0
    puts = [(k, qualified(k, put_code)) for k in listed if k < K0 and qualified(k, put_code) is not None]
    calls = [(k, qualified(k, call_code)) for k in listed if k > K0 and qualified(k, call_code) is not None]
    out["n_put"], out["n_call"] = len(puts), len(calls)
    if not puts:
        out["reason"] = "missing_put_wing"
        return out
    if not calls:
        out["reason"] = "missing_call_wing"
        return out
    if len(puts) + len(calls) + 1 < min_strikes:
        out["reason"] = "insufficient_strike_count"
        return out
    pts = [(k, q, "put") for k, q in puts] + [(K0, q0, "k0")] + [(k, q, "call") for k, q in calls]
    n = len(pts)
    dks = []
    for i in range(n):
        if i == 0:
            dks.append(pts[1][0] - pts[0][0])
        elif i == n - 1:
            dks.append(pts[-1][0] - pts[-2][0])
        else:
            dks.append((pts[i + 1][0] - pts[i - 1][0]) / 2.0)
    S = 0.0
    for (k, q, _), dk in zip(pts, dks):
        S += dk / (k * k) * q
    term1 = 2.0 * math.exp(rate * T) / T * S
    corr = (F / K0 - 1.0) ** 2 / T
    var = term1 - corr
    out.update(points=pts, dks=dks, term1=term1, corr=corr, var=var, strip_sum=S)
    if var > 0 and math.isfinite(var):
        out.update(status="ok", iv=math.sqrt(var))
    else:
        out["reason"] = "nonpositive_variance" if math.isfinite(var) else "nonfinite_variance"
    return out


def _read_keys(path: Path) -> set:
    if not path.exists():
        return set()
    with open(path, newline="", encoding="utf-8") as fh:
        return {(r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"]) for r in csv.DictReader(fh)}


def _detail_groups(path: Path) -> dict:
    g = defaultdict(list)
    if path.exists():
        with open(path, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                g[(r["ticker"], r["maturity_role"], r["trade_date"], r["normalised_expiry"], float(r["volume_threshold"]), r["k0_policy"])].append(r)
    return g


def write_verification(con: duckdb.DuckDBPyConnection, settings: Settings, out_dir: Path) -> int:
    cfg = settings.variance_pilot
    sp = settings.sql_params(["primary"])
    call_code, put_code = sp["call_code"], sp["put_code"]
    tol = float(cfg["vp_verify_rel_tol"])
    basis, base, min_strikes = float(cfg["vp_day_count_basis"]), float(cfg["vp_rate_base"]), int(cfg["vp_min_strikes_total"])
    all_chains = [tuple(map(str, r)) for r in con.execute(
        "SELECT DISTINCT ticker, maturity_role, CAST(trade_date AS VARCHAR), CAST(normalised_expiry AS VARCHAR) FROM res.vp_chain_results ORDER BY 1, 2, 3, 4").fetchall()]
    ok_chains = [tuple(map(str, r)) for r in con.execute(
        "SELECT DISTINCT ticker, maturity_role, CAST(trade_date AS VARCHAR), CAST(normalised_expiry AS VARCHAR) FROM res.vp_chain_results WHERE status = 'ok' ORDER BY 1, 2, 3, 4").fetchall()]
    n = int(cfg["vp_verify_sample"])
    chosen = set()
    for pool, k in ((all_chains, max(1, n // 2)), (ok_chains, max(1, n // 2))):       # stride samples: includes failures and successes
        if pool:
            step = max(1, len(pool) // k)
            chosen.update(pool[::step][:k])
    detail_path = out_dir / "VP_strike_detail.csv"
    chosen |= _read_keys(detail_path) | _read_keys(out_dir / "VP_gap_examples_strikes.csv")
    keys = sorted(chosen)
    if not keys:
        raise RuntimeError("verification sample is empty")
    con.register("vp_verify_keys", {"k_ticker": np.array([k[0] for k in keys], dtype=object), "k_role": np.array([k[1] for k in keys], dtype=object),
                                    "k_date": np.array([k[2] for k in keys], dtype=object), "k_exp": np.array([k[3] for k in keys], dtype=object)})
    try:
        raw = defaultdict(list)
        meta = {}
        for t, w, d, e, k, ty, c, v, F, dc in con.execute("""
                SELECT o.ticker, o.win, CAST(o.trade_date AS VARCHAR), CAST(o.normalised_expiry AS VARCHAR), o.strike, o.option_type, o.close, o.volume, o.F, o.dte_calendar_days
                FROM res.va_obs o JOIN vp_verify_keys k ON k.k_ticker = o.ticker AND k.k_role = o.win AND k.k_date = CAST(o.trade_date AS VARCHAR)
                     AND k.k_exp = CAST(o.normalised_expiry AS VARCHAR)""").fetchall():
            raw[(t, w, d, e)].append((float(k), ty, None if c is None else float(c), None if v is None else float(v)))
            meta[(t, w, d, e)] = (None if F is None else float(F), None if dc is None else float(dc))
        res = defaultdict(dict)
        for r in con.execute("""
                SELECT r.ticker, r.maturity_role, CAST(r.trade_date AS VARCHAR), CAST(r.normalised_expiry AS VARCHAR), r.volume_threshold, r.k0_policy, r.status, r.failure_reason, r.k0,
                       r.k0_premium, r.n_put_strikes, r.n_call_strikes, r.strip_sum, r.term1, r.forward_correction, r.variance, r.iv
                FROM res.vp_policy_all r JOIN vp_verify_keys k ON k.k_ticker = r.ticker AND k.k_role = r.maturity_role AND k.k_date = CAST(r.trade_date AS VARCHAR)
                     AND k.k_exp = CAST(r.normalised_expiry AS VARCHAR)""").fetchall():
            res[(r[0], r[1], r[2], r[3])][(float(r[4]), r[5])] = r[6:]
    finally:
        con.unregister("vp_verify_keys")
    detail = _detail_groups(detail_path)
    rows, agg = [], defaultdict(lambda: [0, 0, ""])
    cols = ["ticker", "maturity_role", "trade_date", "normalised_expiry", "k0_policy", "volume_threshold", "status", "failure_reason", "status_reason_match", "k0_match", "k0_premium_match",
            "otm_side_counts_match", "strip_sum_match", "forward_correction_match", "variance_match", "iv_match", "strike_rows_match", "endpoint_weights_match",
            "interior_weights_match", "side_selection_strikes_match", "max_rel_diff", "all_ok"]

    def note(name, passed, detail_txt=""):
        agg[name][0] += 1
        if not passed:
            agg[name][1] += 1
            if not agg[name][2]:
                agg[name][2] = detail_txt
    for key in keys:
        F, dc = meta.get(key, (None, None))
        for (thr, pol), stored in sorted(res[key].items()):
            st, reason, k0, k0q, n_put, n_call, strip_sum, term1, corr, var, iv = stored
            rc = reconstruct(raw[key], F, dc, base, thr, pol, basis, min_strikes, call_code, put_code)
            diffs = {}
            ok_reason = (st == rc["status"]) and ((reason or None) == (rc["reason"] or None))
            diffs["k0"] = _rel(k0 if k0 is not None else math.nan, rc["k0"])
            diffs["k0q"] = _rel(k0q if k0q is not None else math.nan, rc["q0"] if rc["points"] else math.nan)   # a K0 premium is stored only when a strip exists
            sides = (n_put == rc["n_put"] and n_call == rc["n_call"]) if rc["points"] else True
            diffs["strip"], diffs["corr"], diffs["var"], diffs["iv"] = (_rel(strip_sum if strip_sum is not None else math.nan, rc["strip_sum"]),
                                                                          _rel(corr if corr is not None else math.nan, rc["corr"]),
                                                                          _rel(var if var is not None else math.nan, rc["var"] if rc["status"] == "ok" else math.nan),
                                                                          _rel(iv if iv is not None else math.nan, rc["iv"]))
            m = {n_: d <= tol for n_, d in diffs.items()}
            det = detail.get((key[0], key[1], key[2], key[3], thr, pol))
            sr = ep = ip = ss = ""
            if det is not None and rc["points"]:
                sr = len(det) == len(rc["points"]) and all(
                    abs(float(r["strike"]) - p[0]) == 0 and r["side"] == p[2] and _rel(float(r["premium"]), p[1]) <= tol and _rel(float(r["delta_k"]), dk) <= tol
                    and _rel(float(r["contribution"]), dk / (p[0] * p[0]) * p[1]) <= tol for r, p, dk in zip(det, rc["points"], rc["dks"]))
                ss = [float(r["strike"]) for r in det] == [p[0] for p in rc["points"]] and [r["side"] for r in det] == [p[2] for p in rc["points"]]
                ep = len(det) >= 2 and _rel(float(det[0]["delta_k"]), rc["dks"][0]) <= tol and _rel(float(det[-1]["delta_k"]), rc["dks"][-1]) <= tol
                ip = all(_rel(float(r["delta_k"]), dk) <= tol for r, dk in zip(det[1:-1], rc["dks"][1:-1]))
            elif det is not None:
                sr = ep = ip = ss = (len(det) == 0)
            checks = {"status_and_failure_reason": ok_reason, "k0_selection": m["k0"], "atm_premium": m["k0q"], "otm_side_counts": sides, "strip_sum": m["strip"],
                      "forward_correction": m["corr"], "annualised_variance": m["var"], "implied_volatility": m["iv"]}
            if det is not None:
                checks.update({"strike_rows_vs_detail_csv": bool(sr), "endpoint_weights": bool(ep), "interior_weights": bool(ip), "included_strikes_and_sides": bool(ss)})
            for nme, passed in checks.items():
                note(nme, passed, f"{key} thr={thr} policy={pol}")
            all_ok = all(checks.values())
            rows.append([*key, pol, thr, st, reason or "", ok_reason, m["k0"], m["k0q"], sides, m["strip"], m["corr"], m["var"], m["iv"], sr, ep, ip, ss,
                         max(diffs.values()), all_ok])
    with open(out_dir / "VP_verification.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        w.writerows(rows)
    with open(out_dir / "VP_verification_summary.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["check_name", "n_checked", "n_violations", "passed", "detail"])
        for name, (nc, nv, det) in sorted(agg.items()):
            w.writerow([name, nc, nv, nv == 0, det])
        w.writerow(["chains_verified", len(keys), 0, True, f"{len(rows)} chain x policy x threshold reconstructions at the base rate"])
    return len(rows)
