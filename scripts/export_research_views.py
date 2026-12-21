"""Export ref.expiry_date_map and the research views from the research DB into sql/02_canonical/research_views.sql.

    python scripts/export_research_views.py                                # full export (read-only on the database)
    python scripts/export_research_views.py --only monthly_expiry_windows  # just that object -> sql/02_canonical/research_windows.sql
Use --only when research_views.sql is already committed/archived and must stay byte-identical. Then commit the generated file. Rebuild later with scripts/build_research_views.py.
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect
from embr.research.views import ResearchViewsError, export_research_views


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--only', nargs='+', metavar='NAME', help='export only these objects to research_windows.sql')
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings, read_only=True)
        path, views = export_research_views(con, only=tuple(args.only) if args.only else None)
    except (ConfigError, ResearchViewsError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"Wrote {path} (views: {', '.join(views)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
