# Open validation questions (not established conclusions)

Each item names the audit check (`res.data_quality_audit.check_name`) that produces evidence.

- [x] **Source schema.** Confirmed by DDL: `options_analytics` is a per-expiry aggregate; per-strike quotes come from
      `market_data_daily` + `instruments`. Still re-confirm live with `init_db.py --inspect` (`meta.source_schema`).
- [ ] **Row-count reconciliation.** Earlier raw counts vs audit outputs: see the manifest waterfall
      (`staging_rowcount_reconciliation`: source total -> filtered -> staged) and `opt_vs_options_analytics`.
- [ ] **Settlement price semantics.** Looks like it repeats underlying levels across strikes/sides while `close` holds
      premiums (`settlement_price_semantics`). Not used as a premium or fallback until resolved.
- [ ] **Futures expiry matching.** Matching against a futures-derived calendar is not independent validation
      (`futures_expiry_vs_option_expiry`, `monthly_option_expiries_without_futures`, `expiry_weekday_distribution`).
      Needs an external exchange expiry calendar.
- [ ] **Futures vs underlying/spot.** Basis plausibility (`futures_vs_option_underlying`, `futures_vs_spot`,
      `option_underlying_vs_spot`, `option_underlying_across_expiries`, `analytics_basis_vs_computed`).
- [ ] **Minimum near-expiry maturity.** 7 days provisional; compare 5 and 10 (`chain_adequacy_sensitivity`,
      `expiry_bracket_availability`).
- [ ] **Strikes per side.** 5 provisional; compare 3 and 8 (`chain_adequacy_sensitivity`).
- [ ] **OTM coverage and continuity** at date x expiry level (`res.chain_coverage`, `strike_continuity`).
- [ ] **Sample definitions.** Price-eligible vs OI-qualified vs strict-liquidity (`sample_sizes`). Strict thresholds are
      placeholders. Positive OI does not prove freshness; zero volume does not prove unusability
      (`price_floor_and_zero_volume`, `stale_close_repeats`).
- [ ] **Price floors / stale prices / missing strikes** (`price_floor_and_zero_volume`, `stale_close_repeats`,
      `strike_continuity`).
- [ ] **Secondary universe viability** (FINNIFTY, MIDCPNIFTY; NIFTYNXT50 candidate): compare coverage per ticker.
- [ ] **Index-name mapping** in `config/universe.yaml` is a guess (`index_mapping`, `unmapped_index_names`).
- [ ] **instrument_contract_daily** only covers Feb 2024 onward; cannot give full-period metadata (`table_coverage`).
