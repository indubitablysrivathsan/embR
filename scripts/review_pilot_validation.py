"""Read-only economic validation of the latest pilot run (database opened read-only; nothing is adopted).

    python scripts/review_pilot_validation.py <latest_run_id>

Writes research/audit/variance_pilot_<run_id>_validation/VPV_*.csv.
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect
from embr.research.variance_pilot_validation import review_validation
from embr.research.variance_pilot_review import PilotReviewError


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        result = review_validation(connect(settings, read_only=True), settings, args.run_id)
    except (ConfigError, PilotReviewError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for k, v in result.items():
        print(f"{k:<28} {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
