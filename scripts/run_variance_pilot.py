"""Model-free implied variance estimator PILOT (research pilot; not production methodology; not an India VIX replication).

    python scripts/run_variance_pilot.py                       # rebuilds the audit tables (all history), then estimates every chain/scenario
    python scripts/run_variance_pilot.py --reuse-audit-tables  # reuse res.va_* from a previous all-history audit run (checked, not trusted blindly)

Requires config/variance_audit.yaml with va_pair_current_expiry / va_pair_next_expiry = null. Writes res.vp_chain_results and
research/audit/variance_pilot_<run_id>/ (CSV blocks, VP_strike_detail.csv, VP_FINDINGS_DRAFT.md). The frozen IV baseline and source views are not modified.
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect, init_db
from embr.research.variance_audit import VarianceAuditError
from embr.research.variance_pilot import VariancePilotError, run_variance_pilot
from embr.runs import finish_run, start_run


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reuse-audit-tables", action="store_true", help="skip rebuilding res.va_* (must hold the all-history universe)")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings)
        init_db(con)
        run_id = start_run(con, "run_variance_pilot", settings.config_version)
        try:
            result = run_variance_pilot(con, settings, run_id, reuse_audit_tables=args.reuse_audit_tables)
            finish_run(con, run_id, "ok", str({k: v for k, v in result.items() if k != "rows_per_block"}))
        except Exception as exc:
            finish_run(con, run_id, "failed", str(exc))
            raise
    except (ConfigError, VariancePilotError, VarianceAuditError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"Variance pilot {run_id}: {result['chains']:,} chains, {result['result_rows']:,} chain x scenario results, {result['detail_rows']:,} detail rows, "
          f"{result['blocks']} CSV blocks, {result['verified_chain_scenarios']:,} independent reconstructions, validation {result['validation']}\nOutput: {result['out_dir']}\nDraft: {result['findings_draft']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
