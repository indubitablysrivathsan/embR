"""Audits, publication tables, figures and manifest (database read-only). Run the review and SQL checks first.

    python scripts/finalise_variance_spread.py <pilot_run_id>
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect
from embr.research.variance_spread_final import finalise, invalidate
from embr.research.variance_pilot_review import PilotReviewError


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    invalidate(settings, args.run_id)      # before the database is opened
    try:
        result = finalise(connect(settings, read_only=True), settings, args.run_id)
    except (ConfigError, PilotReviewError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for k, v in result.items():
        print(f"{k:<40} {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
