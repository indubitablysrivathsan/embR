import csv
import json

import pytest

from embr.research import backtest_feasibility as bf
from embr.research import synthetic_variance as sv
from embr.research.variance_pilot_review import PilotReviewError

from .test_variance_policies import policy_run  # noqa: F401
from .test_variance_spread_final import final  # noqa: F401

CFG = dict(dte_targets={"current": [21], "next": [42]}, entry_window_days=3, variance_notional=2.0, primary=dict(ticker="NIFTY", maturity_role="current", dte_target=21),
           tail=dict(fraction=0.5, min_n=2))


def obs(date, expiry, dte, iv=0.04, rv=0.01, eligible=True, status="OK"):
    return dict(ticker="NIFTY", maturity_role="current", trade_date=date, normalised_expiry=expiry, dte_calendar_days=float(dte), implied_eligible=str(eligible),
                implied_variance=iv, realised_variance_annualised=rv, status=status, rv_status="OK" if status == "OK" else status, variance_spread=None)


def test_entry_uses_only_the_entry_date_and_one_trade_per_expiry():
    rows = [obs("2024-01-04", "2024-01-25", 21, eligible=False), obs("2024-01-05", "2024-01-25", 20), obs("2024-01-07", "2024-01-25", 18)]
    chosen = sv.select_entry(rows, 21, 3)
    assert chosen["trade_date"] == "2024-01-05"
    assert sv.select_entry(rows[:2], 21, 3) == chosen == sv.select_entry(rows[::-1], 21, 3)          # later dates and row order are irrelevant
    assert sv.select_entry([obs("2024-01-03", "2024-01-25", 22), obs("2024-01-08", "2024-01-25", 17)], 21, 3) is None
    trades, coverage = sv.build_trades(rows, {"NIFTY": {"2024-01-25"}}, CFG)
    assert len(trades) == 1 and coverage[("NIFTY", "current", 21)] == (1, 0)


def test_unsettled_entry_is_not_replaced_and_payoff_arithmetic():
    rows = [obs("2024-01-04", "2024-01-25", 21, 0.04, 0.01), obs("2024-02-08", "2024-02-29", 21, 0.02, 0.09),
            obs("2024-03-07", "2024-03-28", 21, rv=None, status="INCOMPLETE_EXPIRY_HORIZON"), obs("2024-03-08", "2024-03-28", 20)]
    calendar = {"NIFTY": {"2024-01-25", "2024-02-29", "2024-03-28"}}
    trades, coverage = sv.build_trades(rows, calendar, CFG)
    assert [t["payoff"] for t in trades[:2]] == pytest.approx([0.06, -0.14]) and trades[2]["payoff"] is None and trades[2]["entry_date"] == "2024-03-07"
    s = dict(zip(sv.SUMMARY_COLS, sv.summarise(trades, coverage, CFG)[0]))
    assert (s["n_trades"], s["n_unsettled"], s["positive_fraction"]) == (2, 1, 0.5)
    assert s["cumulative_payoff"] == pytest.approx(-0.08) and s["max_drawdown"] == pytest.approx(0.14) and s["expected_shortfall"] == pytest.approx(-0.14)


def read(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_freeze_gate_reconciliation_and_repeatability(final, monkeypatch):
    con, s, _, publication = final
    folder = publication.parent
    base = sv.load_config(s)
    cfg = dict(base, source_run_id="pol-run", entry_window_days=40, dte_targets={"current": [40], "next": [90]}, bootstrap=dict(base["bootstrap"], replications=50))
    monkeypatch.setattr(sv, "load_config", lambda _: cfg)
    frozen = {p.name: p.read_bytes() for p in folder.glob("*.csv")}
    with pytest.raises(PilotReviewError, match="not accepted"):
        sv.run(s)
    manifest = publication / "manifest.json"
    if not manifest.is_file():
        from embr.research import variance_spread_final as fin
        fin.finalise(con, s, "pol-run", figures=False)
    cfg["accepted_freeze_fingerprint"] = "wrong"
    with pytest.raises(PilotReviewError, match="differs from the accepted"):
        sv.run(s)
    cfg["accepted_freeze_fingerprint"] = json.loads(manifest.read_text())["output_fingerprint"]
    out = sv.run(s)
    folder_out = s.path("audit_dir") / "synthetic_variance_pol-run"
    assert out["trades"] > 0 and all(r["n_violations"] == "0" for r in read(folder_out / "SV06_sql_checks.csv"))
    first = read(folder_out / "SV_fingerprint.csv")
    sv.run(s)
    assert read(folder_out / "SV_fingerprint.csv") == first
    assert {p.name: p.read_bytes() for p in folder.glob("*.csv")} == frozen
    trades = read(folder_out / "SV01_trades.csv")
    trades[0]["entry_date"] = "1999-01-01"
    with open(folder_out / "SV01_trades.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(trades[0]))
        w.writeheader()
        w.writerows(trades)
    assert sv.reconcile(folder_out, folder, cfg)[0][2] > 0


def test_feasibility_rejects_missing_marks_without_moving_the_strike(policy_run):  # noqa: F811
    con, s, *_ = policy_run
    cfg = bf.load_config(s)
    records, extra = bf.audit_cycles(con, s, cfg)
    passing = [r for r in records if not r["first_failed_stage"] and r["n_sessions"] > 3]
    assert passing and len({(r["ticker"], r["maturity_role"], r["dte_target"], r["expiry"]) for r in records}) == len(records)
    assert records == bf.audit_cycles(con, s, cfg)[0]
    for row in bf.waterfall(records):
        if row[3] == len(bf.STAGES):
            assert row[-1] == sum((r["ticker"], r["maturity_role"], r["dte_target"]) == tuple(row[:3]) and not r["first_failed_stage"] for r in records)
    target = passing[0]
    key = (target["ticker"], target["maturity_role"], target["dte_target"], target["expiry"])
    day = sorted({r[0] for r in extra["paths"][key]})[2]
    where = "ticker = ? AND normalised_expiry = CAST(? AS DATE) AND strike = ? AND trade_date = ?"
    args = [target["ticker"], target["expiry"], target["strike"], day]
    con.execute(f"CREATE TEMP TABLE removed_rows AS SELECT * FROM main.opt_eod_normalised WHERE {where}", args)
    try:
        con.execute(f"DELETE FROM main.opt_eod_normalised WHERE {where}", args)
        after = next(r for r in bf.audit_cycles(con, s, cfg)[0] if (r["ticker"], r["maturity_role"], r["dte_target"], r["expiry"]) == key)
    finally:
        con.execute("INSERT INTO main.opt_eod_normalised SELECT * FROM removed_rows")
        con.execute("DROP TABLE removed_rows")
    assert bf.audit_cycles(con, s, cfg)[0] == records
    assert after["first_failed_stage"] == "daily_option_marks" and after["strike"] == target["strike"]
    v = bf.verdict(records, extra["availability"], cfg)
    assert v["verdict"] == "BLOCKED" and v["pnl_permitted"] is False
