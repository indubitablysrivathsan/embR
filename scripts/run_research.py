"""Research stages. Currently implemented: ``iv`` (per-contract Black-76 implied volatility).

The discrete variance strip / constant-maturity IV stages are intentionally NOT implemented in this phase.

    python scripts/run_research.py iv                  # requires iv.iv_methodology_frozen: true
    python scripts/run_research.py iv --allow-unfrozen # exploratory run, rows stamped methodology_frozen = FALSE
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect, init_db
from embr.research.iv import IVStageError, run_iv
from embr.runs import finish_run, start_run


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["iv"])
    ap.add_argument("--allow-unfrozen", action="store_true", help="run even though the methodology is not frozen")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings)
        init_db(con)
        run_id = start_run(con, f"run_research {args.stage}", settings.config_version)
        try:
            result = run_iv(con, settings, run_id, allow_unfrozen=args.allow_unfrozen)
            finish_run(con, run_id, "ok", str(result))
        except Exception as exc:
            finish_run(con, run_id, "failed", str(exc))
            raise
    except (ConfigError, IVStageError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"IV run {run_id}: {result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
