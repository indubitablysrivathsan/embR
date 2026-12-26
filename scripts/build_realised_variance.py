"""Build expiry-matched realised variance beside the frozen implied variance (database opened read-only; writes CSV only).

    python scripts/build_realised_variance.py <pilot_run_id>

Output: research/audit/realised_variance_<run_id>/RV_*.csv
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect
from embr.research.realised_variance import build
from embr.research.variance_pilot_review import PilotReviewError


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        result = build(connect(settings, read_only=True), settings, args.run_id)
    except (ConfigError, PilotReviewError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for k, v in result.items():
        print(f"{k:<36} {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
