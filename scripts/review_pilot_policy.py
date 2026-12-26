"""Read-only K0 / wing threshold review of an existing variance pilot run (no re-estimation, database opened read-only).

    python scripts/review_pilot_policy.py <run_id>

Writes research/audit/variance_pilot_<run_id>_review/VPR_*.csv. The run id must be the LATEST pilot run.
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect
from embr.research.variance_pilot_review import PilotReviewError, review_run


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings, read_only=True)
        result = review_run(con, settings, args.run_id)
    except (ConfigError, PilotReviewError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for name, n in result["rows_per_block"].items():
        print(f"{name:<28} {n:>6} rows")
    print(f"Output: {result['out_dir']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
