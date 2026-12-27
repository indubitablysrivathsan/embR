"""Import candL contract specifications into the research database (candL is opened read-only).

    python scripts/import_contract_terms.py [--source PATH_TO_candl.duckdb]     # default: SOURCE_DB_PATH from .env
"""
import argparse
import sys
from dataclasses import replace
from pathlib import Path

from embr.config import ConfigError, load_settings
from embr.db import connect
from embr.ingestion.contract_terms import ContractTermsError, run

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--source", type=Path)
args = ap.parse_args()
settings = load_settings()
if args.source:
    settings = replace(settings, source_db_path=args.source.resolve())
try:
    for k, v in run(connect(settings), settings).items():
        print(f"{k:<18} {v}")
except (ContractTermsError, ConfigError) as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    sys.exit(2)
