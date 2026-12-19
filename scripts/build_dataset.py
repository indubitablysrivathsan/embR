"""Extract from the read-only source into stg.* and build canonical views."""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import attach_source, connect, init_db
from embr.ingestion.canonical import CanonicalError, build_canonical
from embr.ingestion.extract import ExtractionError, SPEC_BY_TABLE, run_extraction
from embr.runs import finish_run, start_run


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", action="store_true", help="only run extraction")
    ap.add_argument("--canonical", action="store_true", help="only build canonical views (no source needed)")
    ap.add_argument("--groups", nargs="+", help="universe groups (default: extract_groups in universe.yaml)")
    ap.add_argument("--tables", nargs="+", choices=list(SPEC_BY_TABLE), help="restrict extraction to these tables")
    ap.add_argument("--skip-source-count", action="store_true", help="skip the second source scan used for reconciliation")
    args = ap.parse_args()
    do_stage = args.stage or not args.canonical
    do_canon = args.canonical or not args.stage

    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings)
        init_db(con)
        run_id = start_run(con, "build_dataset " + " ".join(sys.argv[1:]), settings.config_version)
        try:
            if do_stage:
                attach_source(con, settings)
                run_extraction(con, settings, run_id, args.groups, args.tables,
                               verify_source_counts=False if args.skip_source_count else None)
            if do_canon:
                build_canonical(con, settings)
            finish_run(con, run_id, "ok")
        except Exception as exc:
            finish_run(con, run_id, "failed", str(exc))
            raise
    except (ConfigError, ExtractionError, CanonicalError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
