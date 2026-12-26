"""Read-only final eligibility universe, a freeze CANDIDATE (database opened read-only; no estimate is changed).

    python scripts/review_pilot_final_eligibility.py <latest_run_id>

Writes research/audit/variance_pilot_<run_id>_final_eligibility/VPF_*.
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect
from embr.research.variance_final_eligibility import review_final_eligibility
from embr.research.variance_pilot_review import PilotReviewError


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        result = review_final_eligibility(connect(settings, read_only=True), settings, args.run_id)
    except (ConfigError, PilotReviewError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for k, v in result.items():
        print(f"{k:<28} {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
