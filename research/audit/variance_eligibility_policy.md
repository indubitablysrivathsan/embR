# Variance research eligibility: FREEZE CANDIDATE (pending direct database verification)

Settings: `config/variance_final_eligibility.yaml`. This decides which observations enter research; it changes no estimate.

## Rule
- K0: highest listed strike at or below the futures close (unchanged). Both legs need a positive close (`k0_two_leg`) **and** volume of at least 1 contract.
- OTM wings: volume of at least 10. Sensitivities: 1 and 100, with the K0 rule held fixed.
- T > 0 and estimator status `ok`. Expiry-day chains are counted separately.
- No interpolation, gap repair, tail truncation or parity cutoff.

## Populations (never pooled)
| Population | Series |
|---|---|
| primary | NIFTY current, BANKNIFTY current (two series) |
| conditional_secondary | NIFTY next |
| experimental | BANKNIFTY next: filtering removes much of the stress sample |

## Reported from direct SQL (to be reproduced by `VPF_*`)
10,756 chains, 260 expiry-day, 10,496 with T > 0, 10,455 successful, 9,272 eligible (BANKNIFTY current 2,563, next 1,837; NIFTY current 2,568, next 2,304).

## Open before freezing
1. BANKNIFTY next: direct SQL 1,837 against 1,828 attributed to review v2.
2. `VPF_reconciliation` passes on the real database and two runs give identical `VPF_fingerprint`.

## Known limits
Close prices, not bid/ask; a traded K0 leg can still be stale; strike gaps are measured, not corrected; stress retention differs by population.

    python scripts/review_pilot_final_eligibility.py <latest_run_id>
    python scripts/run_reconcile_sql.py <latest_run_id>
