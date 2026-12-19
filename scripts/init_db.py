"""Create the research database schemas; optionally inspect the read-only source."""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import attach_source, connect, init_db
from embr.ingestion.source import inspect_schema, source_inventory
from embr.runs import finish_run, start_run


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--inspect", action="store_true", help="attach the source read-only, snapshot schema and inventory")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings)
        init_db(con)
        if args.inspect:
            run_id = start_run(con, "init_db --inspect", settings.config_version)
            try:
                attach_source(con, settings)
                inspect_schema(con, settings, run_id)
                source_inventory(con, settings, run_id)
                finish_run(con, run_id, "ok")
            except Exception as exc:
                finish_run(con, run_id, "failed", str(exc))
                raise
    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
