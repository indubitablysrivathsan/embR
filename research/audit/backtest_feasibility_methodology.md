# Contract-level feasibility audit. Coverage only: no P&L, no strategy.

Stages are those in `backtest_feasibility.STAGES`, applied in order; a cycle is counted at the first it fails. Entry is by calendar, strike is fixed at entry and
never moved to find data. Zero-volume, unchanged-close, settlement-price, execution-lag, raw-expiry and lot-size fields are flags, not filters.
Index close on expiry is assumed to be the settlement value; this needs checking against exchange rules. The verdict is never an automatic pass.

## Contract terms
Lot sizes come from `stg.contract_terms` (`scripts/import_contract_terms.py`), matched on exact instrument key and trade date for the call, the put and the
futures hedge, every session from entry to expiry. No forward fill, no index-wide value, nothing before the source starts. Call and put must agree; a different
futures lot is flagged, not assumed away. Mark completeness (the waterfall) and term completeness are reported separately. Gross, net and capital feasibility are
separate verdicts; `margin_pct` is stored but is not treated as historical margin.
