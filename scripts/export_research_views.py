"""Export ref.expiry_date_map and the research views from the research DB into sql/02_canonical/research_views.sql.

    python scripts/export_research_views.py            # export (read-only on the database)
Then commit the generated file. Rebuild later with scripts/build_research_views.py.
"""
from __future__ import annotations

import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect
from embr.research.views import ResearchViewsError, export_research_views


def main() -> int:
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings, read_only=True)
        path, views = export_research_views(con)
    except (ConfigError, ResearchViewsError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"Wrote {path} (views: {', '.join(views)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
