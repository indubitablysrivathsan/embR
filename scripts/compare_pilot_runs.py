"""Compare two variance-pilot output folders numerically (run id and other run-specific metadata ignored).

    python scripts/compare_pilot_runs.py <run_id_a> <run_id_b> [--rel-tol 1e-12] [--out comparison.csv]

Arguments may be run ids (resolved under the audit directory as variance_pilot_<run_id>) or folder paths. Files present in only one run (e.g. blocks
added by a later code version) are listed but do not fail the comparison. Exit code 0 = every common file identical or numerically equal.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from embr.config import ConfigError, load_settings
from embr.research.variance_pilot_compare import compare_runs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_a")
    ap.add_argument("run_b")
    ap.add_argument("--rel-tol", type=float, default=1e-12)
    ap.add_argument("--out", help="write the per-file comparison to this CSV")
    args = ap.parse_args()
    try:
        audit = load_settings().path("audit_dir")
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    dirs = [Path(x) if Path(x).is_dir() else audit / f"variance_pilot_{x}" for x in (args.run_a, args.run_b)]
    for d in dirs:
        if not d.is_dir():
            print(f"ERROR: {d} not found", file=sys.stderr)
            return 2
    res = compare_runs(dirs[0], dirs[1], args.rel_tol)
    bad = [r for r in res if r["status"] == "different"]
    for r in res:
        print(f"{r['status']:<18} {r['file']:<40} rows {r['n_rows_a']}/{r['n_rows_b']} cells {r['n_cells']} max_rel_diff {r['max_rel_diff']:.3g} {r['first_mismatch']}")
        if r["record_a"]:
            print(f"    run a: {r['record_a']}\n    run b: {r['record_b']}")
    both = [r for r in res if r["status"] in ("identical", "numerically_equal", "different")]
    print(f"\n{len(both)} common files compared, {len(bad)} different, {sum(r['status'].startswith('only') for r in res)} present in only one run.")
    if args.out:
        with open(args.out, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(res[0].keys()))
            w.writeheader()
            w.writerows(res)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
