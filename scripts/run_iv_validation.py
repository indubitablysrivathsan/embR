"""Re-run the IV validation checks (reconciliation, bounds, rate sensitivity, extremes, continuity) as CSVs.

    python scripts/run_iv_validation.py                 # latest run in res.iv_contract_daily
    python scripts/run_iv_validation.py --run-id <id>
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect
from embr.research.iv_validation import IVValidationError, run_iv_validation


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-id", help="IV run id (default: latest)")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings, read_only=True)
        result = run_iv_validation(con, settings, args.run_id)
    except (ConfigError, IVValidationError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"IV validation for {result['iv_run_id']}: {result['rows']}\nCSVs: {result['out_dir']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
