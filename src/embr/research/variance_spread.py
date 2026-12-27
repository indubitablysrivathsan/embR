"""Stage A: the statistical sample. Read-only on the database; reads the completed RV output and writes new CSVs only."""
from __future__ import annotations

import csv
import hashlib
import math
from collections import Counter

import duckdb
import yaml

from ..config import Settings
from ..volatility.variance_eligibility import k0_exclusion
from .realised_variance import output_dir as rv_dir
from .variance_final_eligibility import LEGS_SQL, load_policy
from .variance_pilot_eligibility import _write
from .variance_pilot_review import PilotReviewError, check_run_matches_tables

KEY = ["ticker", "maturity_role", "trade_date", "normalised_expiry"]
CARRY = KEY + ["run_id", "policy_id", "dte_calendar_days", "dte_sessions", "dte_group", "year", "period", "regime", "maturity_years", "implied_variance", "implied_volatility",
               "realised_variance_annualised", "realised_volatility", "n_observed_returns", "implied_eligible", "eligibility_exclusion_reason", "rv_status", "status", "warnings"]
EXTRA = ["sample", "classification", "expiry_year", "variance_spread", "volatility_spread", "term1", "forward_correction", "k0_put_volume", "k0_call_volume",
         "max_gap_multiple", "gap_excess_share", "spread_r05", "spread_r07", "spread_vol1", "spread_vol10", "spread_vol100", "config_md5"]
COLUMNS = CARRY + EXTRA
RATE_COLS = {0.05: "spread_r05", 0.07: "spread_r07"}


def load_config(settings: Settings) -> dict:
    with open(settings.root / "config" / "variance_spread_review.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def config_md5(settings: Settings) -> str:
    return hashlib.md5((settings.root / "config" / "variance_spread_review.yaml").read_bytes()).hexdigest()


def spread_dir(settings: Settings, run_id: str):
    return settings.path("audit_dir") / f"variance_spread_{run_id}"


def rate_variance(term1: float, correction: float, T: float, rate: float, base: float) -> float:
    """The rate enters the strip formula only through e^{rT} on the first term, so another flat rate is an exact rescaling."""
    return term1 * math.exp((rate - base) * T) - correction


def sample_label(status: str, ticker: str, role: str, implied_variance, rv_status: str) -> tuple[str, str]:
    if status == "OK":
        sample = "primary" if role == "current" else "conditional" if ticker == "NIFTY" else "experimental"
        return sample, "eligible_ok"
    if status == "NONPOSITIVE_MATURITY":
        return "excluded", "nonpositive_maturity"
    if implied_variance is None:
        return "excluded", "estimator_failed"
    if rv_status != "OK":
        return "excluded", "rv_incomplete"
    return ("selection_diagnostic", "ineligible_computable") if status == "INELIGIBLE_IMPLIED_VARIANCE" else ("excluded", "rv_incomplete")


def read_rv(settings: Settings, run_id: str) -> list[dict]:
    folder = rv_dir(settings, run_id)
    path, fp = folder / "RV_observations.csv", folder / "RV_fingerprint.csv"
    if not path.is_file() or not fp.is_file():
        raise PilotReviewError(f"realised variance output not found in {folder}: build it first")
    with open(fp, newline="", encoding="utf-8") as fh:
        stored = {r["file"]: r["md5"] for r in csv.DictReader(fh)}
    if stored.get(path.name) != hashlib.md5(path.read_bytes()).hexdigest():
        raise PilotReviewError(f"{path} does not match its fingerprint; rebuild the realised variance output")
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _f(x):
    return None if x in ("", None) else float(x)


def build_sample(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> list[dict]:
    cfg, pol = load_config(settings), load_policy(settings)
    check_run_matches_tables(con, settings, settings.path("audit_dir") / f"variance_pilot_{run_id}")
    rv = read_rv(settings, run_id)
    keys = [tuple(r[k] for k in KEY) for r in rv]
    if len(set(keys)) != len(keys):
        raise PilotReviewError("duplicate observation keys in RV_observations.csv")
    primary = float(pol["primary_wing_threshold"])
    pilot = {}
    for t, role, d, x, thr, status, var, term1, corr, T, gap, excess in con.execute(
            """SELECT ticker, maturity_role, trade_date, normalised_expiry, volume_threshold, status, variance, term1, forward_correction, maturity_years,
                      max_gap_multiple, gap_excess_share_of_strip FROM res.vp_policy_results WHERE k0_policy = ?""", [pol["estimator_k0_policy"]]).fetchall():
        pilot[(t, role, str(d), str(x), float(thr))] = (status, var, term1, corr, T, gap, excess)
    sp = settings.sql_params(["primary"])
    legs = {(r[0], str(r[1]), str(r[2])): r[3:] for r in con.execute(LEGS_SQL, {"put": sp["put_code"], "call": sp["call_code"]}).fetchall()}
    base, md5 = float(cfg["rate_base"]), config_md5(settings)
    out = []
    for r in rv:
        key = tuple(r[k] for k in KEY)
        if (*key, primary) not in pilot:
            raise PilotReviewError(f"no pilot result for {key}")
        status, var, term1, corr, T, gap, excess = pilot[(*key, primary)]
        iv, real = _f(r["implied_variance"]), _f(r["realised_variance_annualised"])
        if iv is not None and (status != "ok" or not math.isclose(iv, var, rel_tol=1e-12)):
            raise PilotReviewError(f"implied variance in the RV output differs from the pilot for {key}")
        if iv is not None and (not math.isfinite(iv) or iv <= 0) or real is not None and (not math.isfinite(real) or real < 0):
            raise PilotReviewError(f"invalid implied or realised variance for {key}")
        rec = {c: r[c] for c in CARRY}
        rec["sample"], rec["classification"] = sample_label(r["status"], r["ticker"], r["maturity_role"], iv, r["rv_status"])
        leg = legs.get((key[0], key[2], key[3]))
        pv, cv = (leg[2], leg[4]) if leg else (None, None)
        have = iv is not None and real is not None and r["rv_status"] == "OK"
        spread = iv - real if have else None
        if r["status"] == "OK" and not math.isclose(spread, float(r["variance_spread"]), rel_tol=1e-9, abs_tol=1e-12):
            raise PilotReviewError(f"spread arithmetic differs from the RV output for {key}")
        rec.update(expiry_year=r["normalised_expiry"][:4], variance_spread=spread,
                   volatility_spread=math.sqrt(iv) - math.sqrt(real) if have else None, term1=term1 if iv is not None else None,
                   forward_correction=corr if iv is not None else None, k0_put_volume=pv, k0_call_volume=cv, max_gap_multiple=gap, gap_excess_share=excess, config_md5=md5)
        for rate, col in RATE_COLS.items():
            rec[col] = rate_variance(term1, corr, T, rate, base) - real if have else None
        for thr in cfg["volume_scenarios"]:          # K0 rule held fixed; only the wing threshold changes
            res = pilot.get((*key, float(thr)))
            ok = bool(res and res[0] == "ok" and r["rv_status"] == "OK" and leg and k0_exclusion(leg[1], leg[2], leg[3], leg[4], float(pol["k0_min_volume_each_leg"])) == "")
            rec[f"spread_vol{thr}"] = res[1] - real if ok else None
        out.append(rec)
    counts = Counter(f"{r['ticker']}/{r['maturity_role']}" for r in out if r["status"] == "OK")
    if cfg.get("expected_successful") and dict(counts) != cfg["expected_successful"]:
        raise PilotReviewError(f"successful observations {dict(sorted(counts.items()))} differ from expected {cfg['expected_successful']}")
    return out


CALENDAR_FILE = "VSR00_expiry_calendar.csv"


def expiry_calendar(con) -> list[tuple[str, str]]:
    """Every monthly contract expiry from the upstream windows view, whether or not any chain was observed or eligible."""
    return [(t, str(d)) for t, d in con.execute("SELECT DISTINCT ticker, CAST(current_expiry AS DATE) FROM main.monthly_expiry_windows ORDER BY 1, 2").fetchall()]


def build(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> dict:
    rows = build_sample(con, settings, run_id)
    out = spread_dir(settings, run_id)
    out.mkdir(parents=True, exist_ok=True)
    calendar = expiry_calendar(con)
    unknown = sorted({(r["ticker"], r["normalised_expiry"]) for r in rows} - set(calendar))
    if unknown:
        raise PilotReviewError(f"{len(unknown)} sample expiries are not in monthly_expiry_windows, e.g. {unknown[:3]}")
    _write(out / CALENDAR_FILE, ["ticker", "expiry"], [list(c) for c in calendar])
    _write(out / "VSR02_observation_sample.csv", COLUMNS, [[r[c] for c in COLUMNS] for r in rows])
    counts = Counter((r["ticker"], r["maturity_role"], r["sample"], r["classification"], r["status"], r["rv_status"]) for r in rows)
    _write(out / "VSR01_sample_reconciliation.csv", ["ticker", "maturity_role", "sample", "classification", "status", "rv_status", "n"], [[*k, n] for k, n in sorted(counts.items())])
    return {"out_dir": str(out), "observations": len(rows), **{f"sample {k}": v for k, v in sorted(Counter(r["sample"] for r in rows).items())}}
