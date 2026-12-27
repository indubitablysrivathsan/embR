"""Contract-level feasibility audit (database read-only; no P&L).

    python scripts/run_backtest_feasibility.py
"""
import argparse

from embr.config import load_settings
from embr.db import connect
from embr.research.backtest_feasibility import run

argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
settings = load_settings()
for k, v in run(connect(settings, read_only=True), settings).items():
    print(f"{k:<20} {v}")
