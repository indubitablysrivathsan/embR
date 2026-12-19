# 04_features (deferred)

`forward_estimation.sql`, `otm_selection.sql` and `variance_inputs.sql` are intentionally NOT written yet.
They depend on the validation outcomes (min-DTE, strike-count thresholds, settlement semantics, option
underlying definition). Until then:

- `res.chain_coverage` (built by `sql/03_validation/chain_coverage.sql`) holds the provisional OTM counts.
- `embr.volatility.forward.implied_forward` is a tested put-call-parity helper for later use.
