"""Publication figures (PNG 300 dpi and PDF). Colour-blind-safe Okabe-Ito palette; fixed metadata so reruns give identical files."""
from __future__ import annotations

from collections import defaultdict
from datetime import date

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt          # noqa: E402
import numpy as np                       # noqa: E402
from matplotlib.ticker import PercentFormatter  # noqa: E402

PANELS = [("NIFTY", "current", "NIFTY current (primary)"), ("BANKNIFTY", "current", "BANKNIFTY current (comparison)"),
          ("NIFTY", "next", "NIFTY next (conditional)"), ("BANKNIFTY", "next", "BANKNIFTY next (experimental)")]
COLOURS = ["#0072B2", "#D55E00", "#009E73", "#CC79A7"]
STYLE = {"font.family": "DejaVu Sans", "font.size": 9, "axes.titlesize": 9.5, "axes.labelsize": 9, "legend.fontsize": 8, "xtick.labelsize": 8, "ytick.labelsize": 8,
         "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.alpha": 0.25, "grid.linewidth": 0.6, "pdf.fonttype": 42, "savefig.dpi": 300}
SPREAD = "Variance spread, IV − RV (annualised variance)"


def _save(fig, out, stem):
    names = []
    for ext, meta in (("png", {"Software": None}), ("pdf", {"CreationDate": None, "Producer": None, "Creator": None})):
        fig.savefig(out / f"{stem}.{ext}", bbox_inches="tight", metadata=meta)
        names.append(f"{stem}.{ext}")
    plt.close(fig)
    return names


def _ok(sample, ticker, role):
    return [r for r in sample if r["ticker"] == ticker and r["maturity_role"] == role and r["status"] == "OK"]


def fig_mean_ci(out, table3):
    fig, ax = plt.subplots(figsize=(6.8, 3.0), layout="constrained")
    for i, (t, role, label) in enumerate(PANELS):
        r = next((r for r in table3 if r[0] == t and r[1] == role), None)
        if r is None or r[4] in ("", None):
            ax.text(0, i, "no estimate", va="center", fontsize=8)
            continue
        est = float(r[4])
        if r[5] not in ("", None):
            ax.errorbar(est, i, xerr=[[est - float(r[5])], [float(r[6]) - est]], fmt="o", color=COLOURS[i], capsize=4, lw=1.6, ms=6)
        else:
            ax.plot(est, i, "o", mfc="white", color=COLOURS[i], ms=6)
            ax.annotate("interval not reported", (est, i), xytext=(6, 5), textcoords="offset points", fontsize=7)
    ax.axvline(0, color="black", lw=0.9)
    ax.set_yticks(range(4), [p[2] for p in PANELS])
    ax.invert_yaxis()
    ax.set_ylim(3.6, -0.6)
    ax.set_xlabel("Mean variance spread with 95% CI (3-month moving block bootstrap)")
    ax.ticklabel_format(axis="x", style="plain")
    return _save(fig, out, "figure1_mean_spread_ci")


def fig_distributions(out, sample):
    fig, axes = plt.subplots(4, 2, figsize=(7.2, 8.4), layout="constrained")
    for i, (t, role, label) in enumerate(PANELS):
        s = np.array([r["variance_spread"] for r in _ok(sample, t, role)])
        left, right = axes[i]
        if s.size:
            left.hist(s, bins=60, color=COLOURS[i])
            left.set_yscale("log")
            lo, hi = np.quantile(s, [0.01, 0.99])
            right.hist(s[(s >= lo) & (s <= hi)], bins=50, color=COLOURS[i])
            outside = int(((s < lo) | (s > hi)).sum())
            right.text(0.02, 0.95, f"{outside} of {s.size} observations outside\n1st–99th percentile (see left)", transform=right.transAxes, va="top", fontsize=7)
            right.set_ylim(0, right.get_ylim()[1] * 1.25)
            for ax in (left, right):
                ax.axvline(0, color="black", lw=0.9)
                ax.locator_params(axis="x", nbins=5)
        left.set_title(f"{label}: full range", loc="left")
        right.set_title("Central 98%", loc="left")
        left.set_ylabel("Count (log)")
        right.set_ylabel("Count")
    fig.supxlabel(SPREAD, fontsize=9)
    return _save(fig, out, "figure2_spread_distributions")


def _yearly(rows):
    g = defaultdict(list)
    for r in rows:
        g[int(r["trade_date"][:4])].append(r["variance_spread"])
    return sorted((y, float(np.mean(v)), len(v)) for y, v in g.items())


def fig_annual(out, sample):
    fig, axes = plt.subplots(4, 1, figsize=(6.8, 7.6), sharex=True, layout="constrained")
    for i, (ax, (t, role, label)) in enumerate(zip(axes, PANELS)):
        data = _yearly(_ok(sample, t, role))
        if data:
            ax.bar([d[0] for d in data], [d[1] for d in data], color=COLOURS[i], width=0.7)
            ax.set_xticks([d[0] for d in data])
        ax.axhline(0, color="black", lw=0.9)
        ax.set_title(label, loc="left")
    fig.supylabel("Mean variance spread by trade year (annualised variance; y-scales differ)", fontsize=9)
    axes[-1].set_xlabel("Trade-date year (first and last years may be partial)")
    return _save(fig, out, "figure3_annual_mean_spread")


def _month(text):
    return date(int(text[:4]), int(text[5:7]), 1)


def fig_rolling(out, rolling):
    fig, axes = plt.subplots(4, 1, figsize=(6.8, 7.6), sharex=True, layout="constrained")
    for i, (ax, (t, role, label)) in enumerate(zip(axes, PANELS)):
        data = [(_month(r["last_month"]), float(r["mean_spread"])) for r in rolling
                if r["ticker"] == t and r["maturity_role"] == role and r["window"] == "rolling" and r["mean_spread"] not in ("", None)]
        if data:
            ax.plot(*zip(*data), marker="o", ms=3, lw=1.3, color=COLOURS[i])
        ax.axhline(0, color="black", lw=0.9)
        ax.set_title(label, loc="left")
    fig.supylabel("Mean variance spread, trailing 24 calendar months (y-scales differ)", fontsize=9)
    axes[-1].set_xlabel("Last month of window (trade date); windows step 6 months, plus the latest")
    return _save(fig, out, "figure4_rolling_mean_spread")


def fig_coverage(out, chains):
    fig, axes = plt.subplots(2, 1, figsize=(6.8, 5.0), sharex=True, layout="constrained")
    for ax, ticker in zip(axes, ("NIFTY", "BANKNIFTY")):
        for role, colour, marker in (("current", "#0072B2", "o"), ("next", "#D55E00", "s")):
            g = defaultdict(list)
            for c in chains:
                if c["ticker"] == ticker and c["maturity_role"] == role and c["positive_maturity"]:
                    g[int(c["trade_date"][:4])].append(c["eligible"])
            if g:
                years = sorted(g)
                ax.plot(years, [np.mean(g[y]) for y in years], marker=marker, ms=4, color=colour, label=f"{role} maturity")
                ax.set_xticks(years)
        ax.set_ylim(0, 1.05)
        ax.yaxis.set_major_formatter(PercentFormatter(1.0))
        ax.set_title(ticker, loc="left")
        ax.set_ylabel("Eligible share")
    axes[0].legend(loc="lower left", frameon=False)
    axes[-1].set_xlabel("Trade-date year (share of positive-maturity candidates)")
    return _save(fig, out, "figure5_eligibility_coverage")


def fig_iv_rv(out, sample):
    fig, axes = plt.subplots(2, 1, figsize=(6.8, 5.4), sharex=True, layout="constrained")
    for ax, ticker in zip(axes, ("NIFTY", "BANKNIFTY")):
        g = defaultdict(list)
        for r in _ok(sample, ticker, "current"):
            g[r["normalised_expiry"]].append((r["implied_variance"], r["realised_variance_annualised"]))
        if g:
            x = [date.fromisoformat(e) for e in sorted(g)]
            means = np.array([np.mean(g[e], axis=0) for e in sorted(g)])
            ax.plot(x, means[:, 0], color="#0072B2", lw=1.2, label="Implied variance")
            ax.plot(x, means[:, 1], color="#D55E00", lw=1.2, ls="--", label="Realised variance")
            ax.set_yscale("log")
        ax.set_title(f"{ticker} current maturity", loc="left")
        ax.set_ylabel("Annualised variance (log)")
    axes[0].legend(frameon=False, ncols=2, loc="upper right")
    axes[-1].set_xlabel("Expiry date; each point is the mean over that expiry’s eligible observation dates")
    return _save(fig, out, "figure6_implied_vs_realised")


def draw_all(out, sample, tables, rolling, chains) -> list[str]:
    with plt.rc_context(STYLE):
        return (fig_mean_ci(out, tables["table3_primary_inference"][1]) + fig_distributions(out, sample) + fig_annual(out, sample)
                + fig_rolling(out, rolling) + fig_coverage(out, chains) + fig_iv_rv(out, sample))
