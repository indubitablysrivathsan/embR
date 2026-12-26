"""Run the read-only reconciliation SQL against the real database.

    python scripts/run_realised_variance_sql.py <pilot_run_id>
"""
from __future__ import annotations

import argparse
import csv
import sys

from embr.config import load_settings
from embr.db import connect, load_blocks
from embr.research.realised_variance import output_dir


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id")
    args = ap.parse_args()
    s = load_settings()
    out = output_dir(s, args.run_id)
    source = out / "RV_observations.csv"
    if not source.is_file():
        print(f"ERROR: {source} not found: run scripts/build_realised_variance.py first", file=sys.stderr)
        return 2
    con = connect(s, read_only=True)
    for block in load_blocks("08_realised_variance/10_reconcile.sql"):
        cur = con.execute(block.sql.replace("RV_CSV", source.as_posix()))
        header, rows = [d[0] for d in cur.description], cur.fetchall()
        with open(out / f"{block.name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)
        print(f"{block.name:<36} {len(rows)} rows")
    print(f"Output: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
