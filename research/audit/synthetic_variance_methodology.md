# Synthetic variance exposure (Phase 1). Not validated until real outputs are reviewed.

A research construct: payoff = variance notional x (IV - RV), annualised variance. **Not an executable variance swap**, a capital return or evidence of profitability.
No costs, margin, execution or path. The frozen variance-spread methodology and outputs are read, never changed.

- One trade per expiry, per DTE target. Entry: the first date in time order that is implied-eligible with DTE in [target-3, target].
  Eligibility is known on that date. An entry whose horizon is incomplete stays listed as unsettled; no other date replaces it.
- Current targets 21/14/7; next targets 49/42/35 (next maturity is not observed near 21 days). Primary: NIFTY current, 21.
- Unconditional short variance is the only rule. No filter or optimisation.
- Cumulative payoff is a sum in expiry order. Next-maturity trades overlap; the count is reported.
- Intervals: moving block bootstrap over consecutive expiry cycles (3; 1 and 6 as sensitivity), withheld below 10 effective blocks, unadjusted for the many series.
- The daily observation-weighted spread is a different estimand and is reported beside, not as, the trade results.
- Entry and strike use the same close, so the exposure assumes a price that could not necessarily be traded.
