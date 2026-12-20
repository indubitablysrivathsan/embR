# 04_features

Implemented (this phase):

- `iv_inputs.sql` builds `res.iv_inputs`: NIFTY/BANKNIFTY one-month normalised option rows within 1% of spot, matched to
  normalised-expiry futures, with eligibility reason, quality flags and CE/PE parity residuals. Nothing is deleted.
  Run through `python scripts/run_research.py iv` (see `src/embr/research/iv.py`); methodology in `research/audit/iv_methodology.md`.

Deferred (intentionally not written; out of scope until per-contract IV is reviewed):

- `forward_estimation.sql`, `otm_selection.sql`, `variance_inputs.sql` and the discrete variance strip. The strip needs strikes
  beyond 1% of spot, which have not been audited for quote quality.
