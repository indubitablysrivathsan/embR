# Contract-level feasibility audit. Coverage only: no P&L, no strategy.

Stages are those in `backtest_feasibility.STAGES`, applied in order; a cycle is counted at the first it fails. Entry is by calendar, strike is fixed at entry and
never moved to find data. Zero-volume, unchanged-close, settlement-price, execution-lag, raw-expiry and lot-size fields are flags, not filters.
Index close on expiry is assumed to be the settlement value; this needs checking against exchange rules. The verdict is never an automatic pass.
