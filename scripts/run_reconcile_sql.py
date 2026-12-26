"""Run sql/07_variance_pilot/40_reconcile_eligibility.sql read-only and save the rows.

    python scripts/run_reconcile_sql.py <run_id>
"""
from __future__ import annotations

import argparse
import csv
import sys

from embr.config import load_settings
from embr.db import connect


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id")
    args = ap.parse_args()
    s = load_settings()
    sql = (s.root / "sql" / "07_variance_pilot" / "40_reconcile_eligibility.sql").read_text(encoding="utf-8")
    audit = s.path("audit_dir")
    sql = sql.replace("research/audit/variance_pilot_RUN_ID", (audit / f"variance_pilot_{args.run_id}").as_posix())
    cur = connect(s, read_only=True).execute(sql)
    header, rows = [d[0] for d in cur.description], cur.fetchall()
    out = audit / f"reconcile_{args.run_id}.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r[0]] = counts.get(r[0], 0) + 1
    print(counts or "no rows")
    print(f"Output: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
