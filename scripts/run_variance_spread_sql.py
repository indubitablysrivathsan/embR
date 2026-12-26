"""Run the independent read-only SQL checks. Exits 1 if any check has violations.

    python scripts/run_variance_spread_sql.py <pilot_run_id>
"""
from __future__ import annotations

import argparse
import csv
import sys

from embr.config import load_settings
from embr.db import connect, load_blocks
from embr.research.realised_variance import output_dir as rv_dir
from embr.research.variance_spread import spread_dir

FILES = ("09_variance_spread/10_validate_sample.sql", "09_variance_spread/20_validate_aggregates.sql")


def run_checks(con, settings, run_id: str) -> list[tuple]:
    out = spread_dir(settings, run_id)
    paths = {"SAMPLE": out / "VSR02_observation_sample.csv", "RVCSV": rv_dir(settings, run_id) / "RV_observations.csv", "DESC3": out / "VSR03_descriptive_summary.csv",
             "EXPIRY7": out / "VSR07_expiry_level_summary.csv", "WEIGHT8": out / "VSR08_weighted_vs_equal_expiry.csv"}
    results = []
    for f in FILES:
        for block in load_blocks(f):
            sql = block.sql
            for token, path in paths.items():
                sql = sql.replace(f"'{token}'", f"'{path.as_posix()}'")
            results += con.execute(sql).fetchall()
    with open(out / "VSR_sql_checks.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["check_name", "n_checked", "n_violations"])
        w.writerows(results)
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id")
    args = ap.parse_args()
    s = load_settings()
    results = run_checks(connect(s, read_only=True), s, args.run_id)
    for name, n, bad in results:
        print(f"{name:<46} checked={n:<8} violations={bad}")
    return 1 if any(bad or not n for _, n, bad in results) else 0


if __name__ == "__main__":
    sys.exit(main())
