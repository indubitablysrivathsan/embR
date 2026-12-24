"""Model-free implied variance feasibility audit (audit only; no variance estimator, no VRP).

    python scripts/run_variance_audit.py

Reads the existing normalised research views (read-only), rebuilds the derived res.va_* tables, and writes one CSV per
audit block to research/audit/variance_feasibility_<run_id>/ (index.csv lists them). Review the CSVs, then record
findings in research/audit/variance_feasibility_audit.md. The frozen IV v1.0.0 baseline is not touched.
"""
from __future__ import annotations

import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect, init_db
from embr.research.variance_audit import VarianceAuditError, run_variance_audit
from embr.runs import finish_run, start_run


def main() -> int:
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings)
        init_db(con)
        run_id = start_run(con, "run_variance_audit", settings.config_version)
        try:
            result = run_variance_audit(con, settings, run_id)
            finish_run(con, run_id, "ok", str({k: v for k, v in result.items() if k != "rows_per_block"}))
        except Exception as exc:
            finish_run(con, run_id, "failed", str(exc))
            raise
    except (ConfigError, VarianceAuditError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"Variance audit {run_id}: {result['candidate_observations']:,} candidate / {result['observations']:,} selected observations, "
          f"{result['chains']:,} chains, {result['scheduled_sessions']} scheduled sessions, pair validation {result['pair_validation']}, "
          f"{result['blocks']} CSVs\nOutput: {result['out_dir']}\nDraft findings: {result['findings_draft']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
