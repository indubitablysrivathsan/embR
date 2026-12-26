"""Read-only research-sample eligibility and tail-policy experiment. A layer on top of the pilot: the estimator and its defaults are not changed.

A policy = wing volume threshold + ONE factor (K0 rule, moneyness cap, or minimum strikes per side) applied to the k0_two_leg strip.
K0 rules and minimum counts only decide eligibility, so values on common chains are identical by construction. Caps re-estimate the same
formula on fewer strikes (weights recomputed). Nothing is interpolated, winsorised or filled, and no policy is selected.
"""
from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict

import numpy as np
import yaml

from ..config import Settings
from .variance_pilot_eligibility import _q, _write, build_population
from .variance_pilot_review import PilotReviewError, check_run_matches_tables
from .variance_pilot_stress import PERIODS, regimes, trailing_vol
from .variance_pilot_validation import VIX_HIGH, VIX_LOW, VIX_TARGET, reestimate

K0_RULES = ("k0_two_leg", "k0_both_traded", "k0_at_least_one_traded", "k0_both_vol10")
METRICS = ("k0_share", "largest_share", "top3_share", "far10_share", "far20_share", "far30_share", "excess_share", "max_gap_pct", "max_gap_multiple")


def load_config(settings: Settings) -> dict:
    with open(settings.root / "config" / "variance_eligibility_v2.yaml", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    if set(cfg["k0_policies"]) - set(K0_RULES):
        raise PilotReviewError(f"unknown k0 policy in {cfg['k0_policies']}")
    return cfg


def k0_flags(put: tuple | None, call: tuple | None, forward: float, k0: float, rate: float, T: float) -> dict:
    """Liquidity and consistency facts about the K0 legs. A leg is (close, volume, prev_close, prev_gap_sessions) or None.
    parity_gap_pct = |C - P - e^{-rT}(F - K0)| / F, a diagnostic only: large values mean the two closes cannot both be current."""
    out, price = {}, {}
    for name, leg in (("put", put), ("call", call)):
        close, vol, prev, gap = leg if leg else (math.nan,) * 4
        price[name] = close if close is not None and close > 0 else math.nan
        out[f"{name}_priced"] = math.isfinite(price[name])
        out[f"{name}_volume"] = float(vol) if vol is not None and math.isfinite(vol) else 0.0
        out[f"{name}_unchanged"] = bool(out[f"{name}_priced"] and prev == close and gap == 1)
    gap_pct = math.nan
    if out["put_priced"] and out["call_priced"] and math.isfinite(forward) and forward > 0 and math.isfinite(T):
        gap_pct = abs(price["call"] - price["put"] - math.exp(-rate * T) * (forward - k0)) / forward
    out["parity_gap_pct"] = gap_pct
    return out


def k0_reason(rule: str, f: dict) -> str:
    """'' = eligible. Priced legs are a precondition of every rule and are already enforced by the k0_two_leg estimate."""
    if not (f.get("put_priced") and f.get("call_priced")):
        return "k0_missing_leg"
    p, c = f["put_volume"], f["call_volume"]
    if rule == "k0_two_leg":
        return ""
    if rule == "k0_at_least_one_traded":
        return "" if p > 0 or c > 0 else "k0_both_untraded"
    if rule == "k0_both_traded":
        if p > 0 and c > 0:
            return ""
        return "k0_both_untraded" if p <= 0 and c <= 0 else "k0_put_untraded" if p <= 0 else "k0_call_untraded"
    if rule == "k0_both_vol10":
        return "" if p >= 10 and c >= 10 else "k0_leg_below_10"
    raise PilotReviewError(f"unknown k0 rule {rule!r}")


def cap_strikes(strikes: list[dict], cap: float) -> list[dict]:
    return [x for x in strikes if x["side"] == "k0" or abs(x["moneyness"]) <= cap + 1e-12]


def concentration(strikes: list[dict], normal: float) -> dict:
    """Contribution and gap metrics of one strip (each dict: strike, side, moneyness, premium, delta_k, contribution)."""
    total = sum(x["contribution"] for x in strikes)
    share = sorted((x["contribution"] / total for x in strikes), reverse=True)
    k = [x["strike"] for x in strikes]
    gap = max((b - a for a, b in zip(k, k[1:])), default=math.nan)
    ok = math.isfinite(normal) and normal > 0
    forward = strikes[0]["strike"] / (1 + strikes[0]["moneyness"])
    far = {f"far{int(100 * b)}_share": sum(x["contribution"] for x in strikes if x["side"] != "k0" and abs(x["moneyness"]) > b) / total for b in (0.1, 0.2, 0.3)}
    return dict(n_put=sum(x["side"] == "put" for x in strikes), n_call=sum(x["side"] == "call" for x in strikes),
                k0_share=sum(x["contribution"] for x in strikes if x["side"] == "k0") / total, largest_share=share[0], top3_share=sum(share[:3]), **far,
                excess_share=sum((x["delta_k"] - min(x["delta_k"], normal)) / x["strike"] ** 2 * x["premium"] for x in strikes) / total if ok else math.nan,
                max_gap_pct=gap / forward, max_gap_multiple=gap / normal if ok else math.nan)


def policy_list(cfg: dict) -> list[tuple[str, float, str, object]]:
    """(policy_id, wing threshold, factor, level). One factor at a time against the same-threshold reference."""
    out = []
    for w in cfg["wing_thresholds"]:
        out.append((f"w{w}|reference", float(w), "reference", None))
        out += [(f"w{w}|{r}", float(w), "k0", r) for r in cfg["k0_policies"] if r != "k0_two_leg"]
        out += [(f"w{w}|cap={c}", float(w), "cap", c) for c in cfg["moneyness_caps"]]
        out += [(f"w{w}|min_per_side={m}", float(w), "min", m) for m in cfg["min_per_side"]]
    return out + [(f"w{w}|reference", float(w), "reference", None) for w in cfg["stress_thresholds"]]


def apply_policy(factor, level, base: dict, strikes, flags, forward, rate, T, normal) -> dict:
    """base = the stored k0_two_leg outcome {ok, reason, iv}. Returns eligibility, explicit reason, iv and strip metrics."""
    fail = lambda why: dict(eligible=False, reason=why)
    if not base["ok"]:
        return fail(f"estimator:{base['reason']}")
    iv = base["iv"]
    if factor == "k0" and (why := k0_reason(level, flags)):
        return fail(why)
    if factor == "cap":
        strikes = cap_strikes(strikes, level)
        res = reestimate(strikes, forward, rate, T)
        if not res.ok:
            return fail(f"cap:{res.failure_reason}")
        iv = res.implied_vol
        strikes = [dict(strike=float(k), side=s, moneyness=float(k) / forward - 1, premium=float(q), delta_k=float(d), contribution=float(c))
                   for k, s, q, d, c in zip(res.strikes, res.side, res.premium, res.delta_k, res.contribution)]
    m = concentration(strikes, normal)
    if factor == "min":
        short = [n for n, c in (("put", m["n_put"]), ("call", m["n_call"])) if c < level]
        if short:
            return fail("min_count:" + "+".join(short))
    return dict(eligible=True, reason="", iv=iv, **m)


def reasons_text(records) -> str:
    return "|".join(f"{k}={v}" for k, v in sorted(Counter(r["reason"] for r in records if not r["eligible"]).items()))


def _abs_stats(d):
    a = [abs(x) for x in d]
    return [_q(d, 0.5), _q(d, 0.05), _q(d, 0.95), _q(a, 0.5), _q(a, 0.9), _q(a, 0.95), _q(a, 0.99), max(a) if a else math.nan]


def _corr(x, y):
    return float(np.corrcoef(x, y)[0, 1]) if len(x) >= 3 and np.std(x) > 0 and np.std(y) > 0 else math.nan


DIFF_COLS = ["iv_diff_p50", "iv_diff_p05", "iv_diff_p95", "abs_diff_p50", "abs_diff_p90", "abs_diff_p95", "abs_diff_p99", "abs_diff_max"]
G = ["ticker", "maturity_role", "segment"]


def build(con, settings: Settings, cfg: dict):
    """(chain info by id, strike tables by (id, threshold), policy records {policy_id: {id: record}})."""
    thresholds = [float(t) for t in cfg["wing_thresholds"] + cfg["stress_thresholds"]]
    _, tables, _ = build_population(con, settings, {"thresholds": thresholds})          # independently verified strike tables
    rate = float(settings.variance_pilot["vp_rate_base"])
    session = {str(d): i for d, i in con.execute("SELECT trade_date, session_idx FROM res.va_calendar").fetchall()}
    sp = settings.sql_params(["primary"])
    legs = defaultdict(dict)
    for t, d, x, strike, typ, close, vol, prev, gap in con.execute(
            """SELECT ticker, trade_date, normalised_expiry, CAST(strike AS DOUBLE), option_type, CAST(close AS DOUBLE), CAST(volume AS DOUBLE), CAST(prev_close AS DOUBLE),
                      prev_gap_sessions FROM res.va_obs WHERE strike <= F
               QUALIFY dense_rank() OVER (PARTITION BY ticker, trade_date, normalised_expiry ORDER BY strike DESC) = 1""").fetchall():
        legs[(t, str(d), str(x))][typ] = (close, vol, prev, gap)
        legs[(t, str(d), str(x))]["k0"] = strike
    regime = regimes(trailing_vol([(t, session[str(d)], str(x), f) for t, d, x, f in
                                   con.execute("SELECT DISTINCT ticker, trade_date, normalised_expiry, F FROM res.va_obs").fetchall()]))
    info, stored = {}, {}
    for t, role, d, x, cyc, dte, thr, status, reason, iv, F, T, days, normal in con.execute(
            """SELECT ticker, maturity_role, trade_date, normalised_expiry, cycle_current_expiry, dte_group, volume_threshold, status, failure_reason, iv, forward,
                      maturity_years, dte_calendar_days, normal_strike_interval FROM res.vp_policy_results WHERE k0_policy = 'k0_two_leg' ORDER BY ALL""").fetchall():
        if float(thr) not in thresholds or days is None or not days > 0:
            continue                                   # expiry day (T = 0) cannot be estimated under any policy
        cid, date = (t, str(d), str(x)), str(d)
        if cid not in info:
            lg = legs.get(cid, {})
            flags = k0_flags(lg.get(sp["put_code"]), lg.get(sp["call_code"]), F, lg.get("k0", math.nan), rate, T) if lg else {}
            covid = "covid" if any(a <= date <= b for a, b in PERIODS.values()) else "non_covid"
            info[cid] = dict(ticker=t, role=role, date=date, expiry=str(x), cycle=str(cyc), dte_group=dte, session=session[date], forward=F, T=T, days=days, flags=flags,
                             regime=regime.get((t, session[date]), "unknown"), covid=covid)
        stored[(cid, float(thr))] = dict(ok=status == "ok", reason=reason, iv=iv, normal=normal)
    strikes = {((t, d, x), thr): v for (t, _, d, x, thr), v in tables.items()}
    records = {}
    for pid, w, factor, level in policy_list(cfg):
        records[pid] = {cid: apply_policy(factor, level, stored[(cid, w)], strikes.get((cid, w)), c["flags"], c["forward"], rate, c["T"], stored[(cid, w)]["normal"])
                        for cid, c in info.items()}
    return info, strikes, records


def segments(info: dict) -> list[tuple[tuple, list]]:
    g = defaultdict(list)
    for cid, c in sorted(info.items()):
        for s in ("ALL", f"dte:{c['dte_group']}", f"regime:{c['regime']}", f"period:{c['covid']}"):
            g[(c["ticker"], c["role"], s)].append(cid)
    return sorted(g.items())


def outputs(info, records, cfg, vix: dict, min_cycle: int) -> dict[str, tuple[list, list]]:
    policies = policy_list(cfg)
    seg = segments(info)
    ref_id = f"w{cfg['wing_thresholds'][0]}|reference"
    ref = records[ref_id]
    cut = {}
    for cid, r in ref.items():
        if r["eligible"]:
            cut.setdefault((info[cid]["ticker"], info[cid]["role"]), []).append(r["iv"])
    cut = {k: _q(v, 0.9) for k, v in cut.items()}
    high = {cid for cid, r in ref.items() if r["eligible"] and r["iv"] >= cut[(info[cid]["ticker"], info[cid]["role"])]}
    by_session = {(c["ticker"], c["expiry"], c["session"]): cid for cid, c in info.items()}

    k0, wing, tail, conc, ret, cont, cyc, vixrows = ([] for _ in range(8))
    for key, ids in seg:
        for w in cfg["wing_thresholds"]:
            base = records[f"w{w}|reference"]
            for rule in cfg["k0_policies"]:
                recs = records[f"w{w}|reference" if rule == "k0_two_leg" else f"w{w}|{rule}"]
                kept = [i for i in ids if recs[i]["eligible"]]
                out = [i for i in ids if base[i]["eligible"] and not recs[i]["eligible"]]
                n_ok = sum(base[i]["eligible"] for i in ids)
                row = [*key, w, rule, len(ids), n_ok, len(kept), len(kept) / len(ids), len(kept) / n_ok if n_ok else math.nan,
                       max((abs(recs[i]["iv"] - base[i]["iv"]) * 100 for i in kept), default=math.nan)]
                for group in (kept, out):
                    f = [info[i]["flags"] for i in group]
                    gaps = [x["parity_gap_pct"] for x in f if math.isfinite(x.get("parity_gap_pct", math.nan))]
                    row += [_q([100 * base[i]["iv"] for i in group], 0.5), _q([base[i]["k0_share"] for i in group], 0.5), _q(gaps, 0.5), _q(gaps, 0.95),
                            sum(x.get("put_volume") == 0 or x.get("call_volume") == 0 for x in f), sum(bool(x.get("put_unchanged") or x.get("call_unchanged")) for x in f)]
                k0.append(row + [reasons_text([recs[i] for i in ids])])
        a_id = cfg["wing_thresholds"][0]
        for b_id in cfg["wing_thresholds"][1:] + cfg["stress_thresholds"]:
            a, b = records[f"w{a_id}|reference"], records[f"w{b_id}|reference"]
            both = [i for i in ids if a[i]["eligible"] and b[i]["eligible"]]
            only_a = [i for i in ids if a[i]["eligible"] and not b[i]["eligible"]]
            row = [*key, a_id, b_id, len(ids), sum(a[i]["eligible"] for i in ids), sum(b[i]["eligible"] for i in ids), len(both), len(only_a),
                   sum(b[i]["eligible"] and not a[i]["eligible"] for i in ids), _q([100 * a[i]["iv"] for i in only_a], 0.5)]
            row += _abs_stats([100 * (b[i]["iv"] - a[i]["iv"]) for i in both])
            for side in (a, b):
                row += [_q([side[i][m] for i in both], 0.5) for m in ("n_put", "n_call", "max_gap_pct", "excess_share", "k0_share")]
            wing.append(row)
        for pid, w, factor, level in policies:
            recs, base = records[pid], records[f"w{w:g}|reference"]
            kept = [i for i in ids if recs[i]["eligible"]]
            if factor in ("cap", "min"):
                n_ref = sum(base[i]["eligible"] for i in ids)
                removed = [base[i]["n_put"] + base[i]["n_call"] - recs[i]["n_put"] - recs[i]["n_call"] for i in kept]
                tail.append([*key, pid, len(ids), n_ref, len(kept), n_ref - len(kept), _q(removed, 0.5)]
                            + _abs_stats([100 * (recs[i]["iv"] - base[i]["iv"]) for i in kept]) + [reasons_text([recs[i] for i in ids])])
            conc.append([*key, pid, len(kept)] + [_q([recs[i][m] for i in kept], q) for m in METRICS for q in (0.5, 0.95)])
            hv = [i for i in ids if i in high]
            ret.append([*key, pid, len(ids), len(kept), len(kept) / len(ids), len(hv), sum(recs[i]["eligible"] for i in hv),
                        sum(recs[i]["eligible"] for i in hv) / len(hv) if hv else math.nan, _q([100 * recs[i]["iv"] for i in kept], 0.5),
                        _q([100 * recs[i]["iv"] for i in kept], 0.95), _q([100 * recs[i]["iv"] for i in kept], 0.99),
                        max((100 * recs[i]["iv"] for i in kept), default=math.nan), reasons_text([recs[i] for i in ids])])
            pairs = []
            for i in kept:
                c = info[i]
                j = by_session.get((c["ticker"], c["expiry"], c["session"] - 1))
                if j and recs[j]["eligible"]:
                    pairs.append((j, i))
            mine = [100 * abs(recs[b]["iv"] - recs[a]["iv"]) for a, b in pairs]
            same = [(a, b) for a, b in pairs if ref[a]["eligible"] and ref[b]["eligible"]]
            theirs = [100 * abs(ref[b]["iv"] - ref[a]["iv"]) for a, b in same]
            own = [100 * abs(recs[b]["iv"] - recs[a]["iv"]) for a, b in same]
            cont.append([*key, pid, len(pairs), _q(mine, 0.5), _q(mine, 0.95), _q(mine, 0.99), max(mine, default=math.nan), sum(x > 5 for x in mine), len(same),
                         _q(own, 0.95), _q(theirs, 0.95), max(own, default=math.nan), max(theirs, default=math.nan)])
            per = defaultdict(lambda: [0, 0])
            for i in ids:
                per[info[i]["cycle"]][0] += 1
                per[info[i]["cycle"]][1] += recs[i]["eligible"]
            cyc.append([*key, pid, len(per), sum(k > 0 for _, k in per.values()), sum(k == 0 for _, k in per.values()), sum(k < min_cycle for _, k in per.values()),
                        min(k / n for n, k in per.values())])
            if key[0] == "NIFTY" and key[1] == "current":          # one VIX table per policy and segment, both maturity roles pooled below
                both_roles = ids + dict(seg).get(("NIFTY", "next", key[2]), [])
                pick = {}
                for i in both_roles:
                    c = info[i]
                    if recs[i]["eligible"] and VIX_LOW <= c["days"] <= VIX_HIGH and c["date"] in vix:
                        cand = (abs(c["days"] - VIX_TARGET), c["expiry"], i)
                        if c["date"] not in pick or cand < pick[c["date"]]:
                            pick[c["date"]] = cand
                chosen = {info[v[2]]["session"]: v[2] for v in pick.values()}
                steps = [(chosen[s - 1], i) for s, i in sorted(chosen.items()) if s - 1 in chosen and info[chosen[s - 1]]["expiry"] == info[i]["expiry"]]
                row = [pid, key[2], len(chosen), len(steps)]
                for source in (recs, ref):          # the policy, then the fixed reference on the SAME chains and day pairs
                    use = [i for i in sorted(chosen.values()) if source[i]["eligible"]]
                    st = [(a, b) for a, b in steps if source[a]["eligible"] and source[b]["eligible"]]
                    d = [100 * source[i]["iv"] - vix[info[i]["date"]] for i in use]
                    row += [len(use), _q(np.abs(d), 0.5), _q(np.abs(d), 0.95), _corr([100 * source[i]["iv"] for i in use], [vix[info[i]["date"]] for i in use]),
                            _corr([source[b]["iv"] - source[a]["iv"] for a, b in st], [vix[info[b]["date"]] - vix[info[a]["date"]] for a, b in st])]
                vixrows.append(row)

    side = [f"{m}_{s}" for s in ("a", "b") for m in ("n_put_p50", "n_call_p50", "max_gap_pct_p50", "excess_share_p50", "k0_share_p50")]
    grp = [f"{m}_{s}" for s in ("eligible", "excluded") for m in ("iv_p50", "k0_share_p50", "parity_gap_p50", "parity_gap_p95", "n_k0_zero_volume", "n_k0_unchanged")]
    return {
        "VPE2_k0_eligibility": (G + ["wing_threshold", "k0_policy", "n_source", "n_estimator_ok", "n_eligible", "share_of_source", "share_of_estimator_ok",
                                     "max_abs_iv_diff_vs_two_leg"] + grp + ["reasons"], k0),
        "VPE2_wing_threshold": (G + ["thr_a", "thr_b", "n_source", "n_a", "n_b", "n_matched", "n_only_a", "n_only_b", "only_a_iv_p50"] + DIFF_COLS + side, wing),
        "VPE2_tail_sensitivity": (G + ["policy", "n_source", "n_reference", "n_eligible", "n_lost_vs_reference", "strikes_removed_p50"] + DIFF_COLS + ["reasons"], tail),
        "VPE2_contribution_concentration": (G + ["policy", "n_eligible"] + [f"{m}_p{q}" for m in METRICS for q in (50, 95)], conc),
        "VPE2_regime_retention": (G + ["policy", "n_source", "n_eligible", "share_of_source", "n_high_vol", "n_high_vol_retained", "high_vol_retention",
                                       "iv_p50", "iv_p95", "iv_p99", "iv_max", "reasons"], ret),
        "VPE2_continuity": (G + ["policy", "n_pairs", "abs_change_p50", "abs_change_p95", "abs_change_p99", "abs_change_max", "n_over_5", "n_same_pairs_as_reference",
                                 "p95_on_same_pairs", "reference_p95_on_same_pairs", "max_on_same_pairs", "reference_max_on_same_pairs"], cont),
        "VPE2_cycle_coverage": (G + ["policy", "n_cycles_source", "n_cycles_retained", "n_cycles_lost", "n_cycles_below_min", "min_cycle_share"], cyc),
        "VPE2_vix_comparison": (["policy", "segment", "n_days", "n_daily_changes"] + [p + m for p in ("", "reference_") for m in
                                 ("n_days_used", "median_abs_diff", "p95_abs_diff", "level_corr", "change_corr")], vixrows),
    }


def extreme_cases(info, strikes, records, cfg):
    a, b = (f"w{w}|reference" for w in cfg["wing_thresholds"][:2])
    n = int(cfg["extreme_cases_per_group"])
    chosen = defaultdict(set)
    groups = defaultdict(list)
    for cid, c in info.items():
        if records[a][cid]["eligible"]:
            groups[(c["ticker"], c["role"])].append(cid)
    for _, ids in sorted(groups.items()):
        both = [i for i in ids if records[b][i]["eligible"]]
        for why, pool, score in (("threshold_difference", both, lambda i: abs(records[b][i]["iv"] - records[a][i]["iv"])),
                                 ("highest_iv", ids, lambda i: records[a][i]["iv"]),
                                 ("k0_parity_gap", ids, lambda i: np.nan_to_num(info[i]["flags"].get("parity_gap_pct", 0.0)))):
            for i in sorted(pool, key=lambda i: (-score(i), i))[:n]:
                chosen[i].add(why)
    for t, d, x in cfg["named_cases"]:
        if (t, d, x) in info:
            chosen[(t, d, x)].add("named")
    cols = ["ticker", "maturity_role", "trade_date", "normalised_expiry", "selected_as", "wing_threshold", "eligible", "reason", "iv", "forward", "parity_gap_pct", "put_volume",
            "call_volume", "put_unchanged", "call_unchanged", "strike", "side", "premium", "delta_k", "share_of_strip", "stale_like"]
    rows = []
    for cid in sorted(chosen):
        c = info[cid]
        for w in cfg["wing_thresholds"][:2]:
            r = records[f"w{w}|reference"][cid]
            head = [c["ticker"], c["role"], c["date"], c["expiry"], "|".join(sorted(chosen[cid])), w, r["eligible"], r["reason"], r.get("iv", math.nan), c["forward"]]
            head += [c["flags"].get(k) for k in ("parity_gap_pct", "put_volume", "call_volume", "put_unchanged", "call_unchanged")]
            for x in strikes.get((cid, float(w)), [{}]):
                rows.append(head + [x.get(k) for k in ("strike", "side", "premium", "delta_k", "share_of_strip", "stale_like")])
    return cols, rows


def findings(run_id, tables) -> str:
    """Numbers only, ALL segment; no verdicts."""
    def table(name, cols, where):
        head, rows = tables[name]
        idx = [head.index(c) for c in cols]
        lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        for r in rows:
            if where(dict(zip(head, r))):
                lines.append("| " + " | ".join(f"{r[i]:.4g}" if isinstance(r[i], float) else str(r[i]) for i in idx) + " |")
        return "\n".join(lines)
    all_ = lambda d: d["segment"] == "ALL"
    return "\n\n".join([
        f"# Eligibility review v2 (draft), run {run_id}",
        "Generated numbers only. No policy is selected. IV differences are in volatility points. K0 rules do not change premiums, so their differences on common chains are zero by construction.",
        "## K0 eligibility", table("VPE2_k0_eligibility", G[:2] + ["wing_threshold", "k0_policy", "n_source", "n_eligible", "share_of_source", "parity_gap_p95_eligible", "parity_gap_p95_excluded"], all_),
        "## Wing threshold, matched chains", table("VPE2_wing_threshold", G[:2] + ["thr_b", "n_a", "n_b", "n_matched", "iv_diff_p50", "abs_diff_p95", "abs_diff_max"], all_),
        "## Retention by regime and period", table("VPE2_regime_retention", G + ["policy", "share_of_source", "high_vol_retention"],
                                                   lambda d: d["policy"].endswith("reference") and d["segment"] in ("ALL", "regime:stress", "period:covid")),
    ]) + "\n"


def review_eligibility_v2(con, settings: Settings, run_id: str) -> dict:
    cfg = load_config(settings)
    run_dir = settings.path("audit_dir") / f"variance_pilot_{run_id}"
    check_run_matches_tables(con, settings, run_dir)
    info, strikes, records = build(con, settings, cfg)
    vix = {str(d): float(c) for d, c in con.execute("SELECT trade_date, median(close) FROM canon.idx_eod WHERE ticker = 'INDIAVIX' AND close > 0 GROUP BY 1").fetchall()}
    tables = outputs(info, records, cfg, vix, int(settings.variance_pilot["vp_min_chains_cycle"]))
    tables["VPE2_extreme_cases"] = extreme_cases(info, strikes, records, cfg)
    flag_keys = ["put_volume", "call_volume", "put_unchanged", "call_unchanged", "parity_gap_pct"]
    pids = [p[0] for p in policy_list(cfg)]
    tables["VPE2_chain_flags"] = (["ticker", "maturity_role", "trade_date", "normalised_expiry", "regime", "period"] + flag_keys + [f"reason|{p}" for p in pids],
                                  [[c["ticker"], c["role"], c["date"], c["expiry"], c["regime"], c["covid"]] + [c["flags"].get(k) for k in flag_keys]
                                   + [records[p][cid]["reason"] or "eligible" for p in pids] for cid, c in sorted(info.items())])
    out = run_dir.parent / f"{run_dir.name}_eligibility_v2"
    out.mkdir(parents=True, exist_ok=True)
    for name, (head, rows) in tables.items():
        _write(out / f"{name}.csv", head, rows)
    (out / "VPE2_findings_draft.md").write_text(findings(run_id, tables), encoding="utf-8")
    names = sorted([f"{n}.csv" for n in tables] + ["VPE2_findings_draft.md"])
    _write(out / "VPE2_fingerprint.csv", ["file", "md5"], [[n, hashlib.md5((out / n).read_bytes()).hexdigest()] for n in names])
    return {"out_dir": str(out), "source_chains": len(info), "policies": len(pids), "named_cases_found": sum((t, d, x) in info for t, d, x in cfg["named_cases"]),
            "note": "" if vix else "No INDIAVIX rows in canon.idx_eod."}
