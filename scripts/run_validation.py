"""Rebuild canonical views, reconcile counts, build chain_coverage, run all audit checks."""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect, init_db
from embr.ingestion.canonical import CanonicalError
from embr.runs import finish_run, start_run
from embr.validation.runner import export_audit_csv, run_validation


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--strict", action="store_true", help="exit 1 if any FAIL rows")
    ap.add_argument("--no-rebuild-canonical", action="store_true")
    ap.add_argument("--skip-chain-coverage", action="store_true", help="reuse existing res.chain_coverage")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings)
        init_db(con)
        run_id = start_run(con, "run_validation", settings.config_version)
        try:
            counts = run_validation(con, settings, run_id, not args.no_rebuild_canonical, args.skip_chain_coverage)
            path = export_audit_csv(con, settings, run_id)
            finish_run(con, run_id, "ok", str(counts))
        except Exception as exc:
            finish_run(con, run_id, "failed", str(exc))
            raise
    except (ConfigError, CanonicalError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"Audit run {run_id}: {counts}\nCSV: {path}")
    return 1 if args.strict and counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
