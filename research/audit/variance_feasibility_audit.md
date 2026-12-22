# embR - model-free implied variance: feasibility audit

**Status: implemented and tested on a crafted synthetic market only. The real-database run and review are NOT done; section 6 is empty until they are.**
Scope is audit only: no variance-strip estimator, no implied-variance series, no realised variance or VRP. The frozen IV v1.0.0 baseline
(`research/audit/baselines/iv_v1_0_0/`, `config/methodology.yaml`) is not touched. Audit settings live in `config/variance_audit.yaml`.

Run: `python scripts/run_variance_audit.py` -> `research/audit/variance_feasibility_<run_id>/*.csv` (38 blocks plus `index.csv`).
The baseline label `iv_v0_1_0_proposed` is the frozen IV "v1.0.0": it is derived from the version string `0.1.0-proposed` in `methodology.yaml`, which must not be edited.
Derived tables `res.va_calendar`, `res.va_obs`, `res.va_chain`, `res.va_chain_liq` are rebuilt on every run; the CSV folder is the record.

## 1. Conventions (all fixed in code, one place each)

| Topic | Convention |
|---|---|
| Universe | NIFTY and BANKNIFTY, never pooled. Every output carries `ticker` and `expiry_window`. |
| Window `current` | Contracts expiring at the current monthly expiry, observed in (previous expiry, current expiry]. This is the existing `opt_monthly_1m` view, unchanged. |
| Window `next` | **Interpretation to confirm.** Contracts expiring at the NEXT monthly expiry N, observed on the same dates, i.e. in (second-previous expiry of N, previous expiry of N]. Their maturity span is (current expiry, N]. This is the only reading that is not redundant with `current` (the alternative, N's own last month, is just `current` for the following cycle) and it is the pair a fixed-maturity interpolation would need. Windows are disjoint per contract. |
| Weeklies | Not separate contracts: only expiries present in `monthly_expiry_windows` enter. |
| Expiry normalisation | Reused as is (`normalised_expiry` from the existing views). Nothing is re-derived. |
| Forward | Normalised futures close, same ticker, trade date and normalised expiry (not spot). Unmatched rows are kept with `F` NULL and reported. |
| Trading-session calendar | **Observed** sessions = distinct trade dates in `canon.idx_eod` and `canon.fut_eod` (weekend sessions kept if present). **Scheduled** sessions are added only after the last observed date and up to the latest expiry needed (section 1a). Validated against known holidays/sessions, fixed-date holidays, gaps and option dates/expiries (`A_calendar_*`). |
| DTE | `dte_sessions = session_idx(normalised_expiry) - session_idx(trade_date)`: trade date excluded, expiry session included, so **expiry day = 0**, the session before = 1. Independent of the ACT/365 calendar-day DTE used by IV v1.0.0. |
| Discounting (bounds, parity only) | `df = exp(-rate * dte_sessions / 252)`, base 6%, scenarios 0/5/6/7%. An audit convention, deliberately separate from the IV methodology. |
| OTM side | vs the forward: put with K < F = `otm_put`; call with K > F = `otm_call`; K = F = `atm`; otherwise `itm_*`. |
| Priced | `close` not NULL and > 0. NULL/<= 0 closes are *confirmed invalid*; unchanged closes are only *evidence* of staleness. |
| Liquidity | Never a single cut: every strip result is reported at volume thresholds `0` (priced only), `1`, `10`, `100`, `1000`. |
| Missing strike | Listed for the same expiry on other dates inside the chain's observed range, absent on this date (data-driven; no assumed grid). `missing_call`/`missing_put` = strike present with only the other type. |
| ATM scale proxy | `sigma_sqrt_t_proxy = straddle / (sqrt(2/pi) * F)` from the priced pair nearest the forward; only a yardstick to express strike reach in "standard deviations". It is not an IV. |

Defects that are never repaired: bound violations, missing strikes, unpriced rows, absent forwards. Nothing is clipped, interpolated or filled.

## 1a. Maturity pair and scheduled sessions (added after the DTE investigation)

**Root cause.** The calendar was built only from observed market dates. An expiry later than the last observed date (the `2026-11-23` next maturity) had no calendar index,
so `dte_sessions` was NULL for every observation of that contract; a trade-date cutoff only hid the symptom and discarded valid November rows. The DTE formula is unchanged
(`expiry_session_idx - trade_session_idx`; expiry day = 0, previous session = 1).

**Fix.** (1) The calendar now appends *scheduled* sessions, never inside the observed range: weekdays after the last observed trade date, up to the latest required expiry,
excluding `va_scheduled_holidays`, plus `va_scheduled_special_sessions`. Each row carries `session_source` (`observed`, `scheduled_weekday`, `scheduled_special`).
(2) The universe is restricted by an explicit maturity pair (`va_pair_current_expiry`, `va_pair_next_expiry`; both null = all history).

**Scheduled-session assumptions (config/variance_audit.yaml).** Source: NSE 2026 trading-holiday circulars. Weekday holidays 2026-10-02, 10-20, 11-10, 11-24, 12-25 (so the
last-Tuesday November expiry 2026-11-24 normalises to Monday 2026-11-23). **Open assumption:** the Diwali Muhurat session on Sunday 2026-11-08 is counted as one session, as earlier
Muhurat dates are if they appear in the observed calendar (`A_calendar_weekend_sessions`). `A_scheduled_session_dependence` shows how many selected DTEs depend on scheduled sessions and
how many would shift by one without the special session. If the observed data already extends past a date, the observed calendar wins and nothing is generated for it.

**Selected pair (C = 2026-10-27, N = 2026-11-23)** - three phases, no trade-date cutoff:

| `pair_phase` | Contract | Observation dates |
|---|---|---|
| `pair_current_maturity` | C | (previous expiry of C, C] |
| `pair_next_maturity_during_current_cycle` | N | the same dates (window `next`) |
| `pair_next_maturity_own_cycle` | N | (C, N]: the November dates (window `current`) |

Not selected: C when it is the *next* maturity of an earlier cycle (`selected_expiry_in_other_phase`) and every contract expiring outside {C, N}, in particular the
2026-12-29 contract (`contract_expiry_outside_selected_pair`). `A_selection_summary` and `A_selection_detail_near_pair` account for every candidate row.

**Validation** (`A_pair_validation`; any failure aborts the run after the CSVs are written): both pair dates have calendar indices; each ticker has a monthly-windows row with
current = N and previous = C; each ticker has observations in all three phases; DTE is non-null for every selected row; no selected contract is outside {C, N} or expires after N;
window assignment is consistent. `A_pair_expiry_verification` shows raw vs normalised expiries, windows rows and map rows around both dates for manual confirmation.
Restricting to a single pair shrinks the audit to roughly one cycle: set both pair settings to null to audit all history with the same calendar fix.

## 2. Output index

| Component | Blocks | Question answered |
|---|---|---|
| A. Expiry and maturity | `A_calendar_*` (6, incl. `A_calendar_scheduled_sessions`), `A_scheduled_session_dependence`, `A_selection_summary`, `A_selection_detail_near_pair`, `A_pair_expiry_verification`, `A_pair_validation`, `A_source_duplicates`, `A_window_summary`, `A_dte_distribution`, `A_dte_validation`, `A_expiry_matching`, `A_forward_match_exceptions`, `A_missing_expiry_observations` | Is the calendar sound, is DTE correct, are windows complete, do options match futures, are there duplicates? |
| B. Strikes and moneyness | `B_chain_strike_counts`, `B_strike_spacing`, `B_forward_moneyness_coverage` | How many strikes, how spaced, how far from the forward, both sides? |
| C. Availability | `C_otm_availability`, `C_call_put_slots`, `C_missing_strikes` | OTM puts/calls per chain, missing types, holes in populated chains. |
| D. Liquidity and price quality | `D_volume_distribution`, `D_price_validity`, `D_stale_evidence` | Volume by moneyness/DTE, invalid premiums, threshold sensitivity, staleness evidence. |
| E. Bounds | `E_bounds_summary`, `E_bounds_magnitude`, `E_bounds_worst` | Violation counts by rate, size in points and ticks, worst cases. |
| F. Parity | `F_parity_summary`, `F_parity_exceedance`, `F_parity_rate_sensitivity` | Parity deviation by DTE, moneyness, pair liquidity; how much a rate assumption explains. |
| G. Integration feasibility | `G_strike_counts`, `G_truncation_points`, `G_band_coverage`, `G_sd_coverage`, `G_gap_distribution` | Does the OTM strip reach +/-1-20% of F, +/-1-4 straddle-sd, with what gaps, at each liquidity threshold? |

## 3. Tests (synthetic, known answers)

`tests/test_variance_audit.py` builds a market with weekend/holiday sessions, a weekly expiry, a FINNIFTY decoy, and injected defects, then checks:
window assignment, scope and duplicate abort; trading-session DTE incl. Saturday session, holidays and expiry-day = 0; calendar validation pass and fail
paths; OTM classification against the forward; call/put pairing counts and exact parity bps; bound counts and magnitudes at two rates; missing strike versus missing
type; missing date, missing forward, null and zero premiums, zero-volume unchanged close; strip extent, gaps and straddle-sd; per-ticker band coverage;
byte-identical re-run. Mutating the DTE, window and pairing SQL each made tests fail.

## 4. Known limits of the design

- Window `next` depends on interpretation (section 1); confirm before reading results.
- The calendar is inferred from the data: a session missing from both index and futures looks like a holiday. `A_calendar_gap_runs` and the known-date checks are the guard.
- Straddle-sd coverage is a rough scale, most reliable for short DTE.
- `monthly_expiry_windows` must be one row per (ticker, current_expiry); otherwise the audit aborts on duplicates.

## 5. Real-database review checklist

1. `python scripts/run_variance_audit.py`; confirm `A_source_duplicates` is all zero and `A_dte_validation` has no violations.
2. `A_calendar_known_checks` all `passed`; inspect `A_calendar_weekday_gaps` (holidays) and `A_calendar_weekend_sessions`.
3. `A_expiry_matching`/`A_forward_match_exceptions`: forward match rate for the `next` window.
4. Read B, C, G by DTE bucket and ticker; read G at several volume thresholds side by side.
5. Compare E/F with the IV audit (near-ATM 0-1% was clean; wider bands are the new information).
6. Record results below. Do not filter or repair anything to improve them.

## 6. Results and decision

_Pending the real-database run._ The decision to record here: whether the data supports a model-free variance strip, for which ticker, expiry window and DTE range,
and under which restrictions (strike range, liquidity filter, truncation), or why it does not.
