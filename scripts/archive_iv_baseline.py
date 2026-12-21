"""Archive (or verify) a frozen IV baseline.

    python scripts/archive_iv_baseline.py --run-id 20261220T202020Z-db93          # label defaults to iv_v<version>
    python scripts/archive_iv_baseline.py --verify iv_v1_0_0

Archiving requires the run's validation CSVs (scripts/run_iv_validation.py --run-id ...) and a FROZEN run.
Commit research/audit/baselines/<label>/ afterwards; the Parquet snapshot in data/exports is git-ignored.
"""
from __future__ import annotations

import argparse
import sys

from embr.config import ConfigError, load_settings, setup_logging
from embr.db import connect
from embr.research.archive import ArchiveError, archive_baseline, verify_baseline


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--run-id", help="frozen IV run to archive")
    g.add_argument("--verify", metavar="LABEL", help="verify an archived baseline against the DB and files")
    ap.add_argument("--label", help="baseline label (default derived from methodology version)")
    args = ap.parse_args()
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        con = connect(settings, read_only=bool(args.verify))
        if args.verify:
            res = verify_baseline(con, settings, args.verify)
            print(f"Baseline {res['label']} (run {res['run_id']}): {'OK' if res['ok'] else 'DRIFT DETECTED'}")
            for p in res["problems"]:
                print(f"  - {p}")
            for n in res["notes"]:
                print(f"  (note) {n}")
            return 0 if res["ok"] else 1
        m = archive_baseline(con, settings, args.run_id, args.label)
    except (ConfigError, ArchiveError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"Archived {m['label']} run {m['run_id']}: {m['logical_row_checksum']['n_rows']:,} rows, "
          f"md5 {m['logical_row_checksum']['md5']}\nManifest: research/audit/baselines/{m['label']}/manifest.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
