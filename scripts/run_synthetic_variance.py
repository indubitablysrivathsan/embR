"""Phase 1 synthetic variance exposure (refuses to run until the variance-spread freeze is accepted in config/synthetic_variance.yaml).

    python scripts/run_synthetic_variance.py
"""
import argparse
import sys

from embr.config import load_settings
from embr.research.synthetic_variance import run
from embr.research.variance_pilot_review import PilotReviewError

argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
try:
    for k, v in run(load_settings()).items():
        print(f"{k:<20} {v}")
except PilotReviewError as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    sys.exit(2)
