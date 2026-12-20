"""Recreate ref.expiry_date_map and the research views from sql/02_canonical/research_views.sql.

Run after scripts/build_dataset.py (the views sit on canon.opt_eod / canon.fut_eod). Idempotent (CREATE OR REPLACE).
"""
from __future__ import annotations

import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect, init_db
from embr.research.views import ResearchViewsError, build_research_views


def main() -> int:
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings)
        init_db(con)
        build_research_views(con)
    except (ConfigError, ResearchViewsError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print("Research views rebuilt.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
