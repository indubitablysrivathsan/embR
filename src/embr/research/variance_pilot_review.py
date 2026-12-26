"""Read-only review of an existing pilot run. Re-estimates nothing: queries the run's tables and summarises its verification file.

The res.vp_* tables hold only the LATEST run, so the run's stored fingerprint must match the database before anything is reported.
"""
from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

import duckdb

from ..config import Settings
from ..db import execute_block, load_blocks

REVIEW_FILE = "07_variance_pilot/30_policy_review.sql"


class PilotReviewError(RuntimeError):
    pass


def _query(con, block, params):
    cur = execute_block(con, block.sql, params)
    return [d[0] for d in cur.description], cur.fetchall()


def _write(path: Path, header, rows) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def check_run_matches_tables(con, settings: Settings, run_dir: Path) -> None:
    path = run_dir / "VP_run_fingerprint.csv"
    if not path.is_file():
        raise PilotReviewError(f"{path} not found: give the id of a run made with the policy-sensitivity code.")
    block = next(b for b in load_blocks("07_variance_pilot/20_sensitivity.sql") if b.name == "VP_run_fingerprint")
    header, rows = _query(con, block, settings.sql_params(["primary"]))
    key = ("table_name", "k0_policy", "rate_scenario", "volume_threshold", "n_rows", "n_ok", "row_md5")
    now = sorted(tuple(str(r[header.index(k)]) for k in key) for r in rows)
    with open(path, newline="", encoding="utf-8") as fh:
        stored = sorted(tuple(r[k] for k in key) for r in csv.DictReader(fh))
    if now != stored:
        raise PilotReviewError(f"The res.vp_* tables do not match {path}: they come from a different run. Pass the latest run id.")


def verification_coverage(run_dir: Path) -> tuple[list[str], list[list]]:
    """Counts per policy x threshold x outcome from VP_verification.csv. n_strike_level = cases also compared strike by strike."""
    with open(run_dir / "VP_verification.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    n, ok, strike = Counter(), Counter(), Counter()
    for r in rows:
        k = (r["k0_policy"], float(r["volume_threshold"]), r["status"], r["failure_reason"])
        n[k] += 1
        ok[k] += r["all_ok"] == "True"
        strike[k] += r["strike_rows_match"] != ""
    header = ["k0_policy", "volume_threshold", "status", "failure_reason", "n_reconstructed", "n_all_checks_ok", "n_strike_level"]
    return header, [[*k, n[k], ok[k], strike[k]] for k in sorted(n)]


def review_run(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str) -> dict:
    run_dir = settings.path("audit_dir") / f"variance_pilot_{run_id}"
    check_run_matches_tables(con, settings, run_dir)
    out = run_dir.parent / f"{run_dir.name}_review"
    out.mkdir(parents=True, exist_ok=True)
    params = settings.sql_params(["primary"])
    counts = {}
    for block in load_blocks(REVIEW_FILE):
        header, rows = _query(con, block, params)
        _write(out / f"{block.name}.csv", header, rows)
        counts[block.name] = len(rows)
    header, rows = verification_coverage(run_dir)
    _write(out / "VPR_verification_coverage.csv", header, rows)
    counts["VPR_verification_coverage"] = len(rows)
    return {"out_dir": str(out), "rows_per_block": counts}
