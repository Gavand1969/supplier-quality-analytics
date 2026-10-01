"""
Supplier-quality analytics: scorecards, defect-rate trending, COPQ summary.

Reads data/incoming_inspections.csv and writes:
    - reports/supplier_scorecard.csv     (vendor performance ranking)
    - reports/monthly_defect_trend.csv   (PPM trend per supplier)
    - reports/category_summary.csv       (defects by part family)
    - reports/copq_summary.csv           (cost of poor quality breakdown)
    - reports/charts/*.png               (visualizations)

Output is what an Operations & Parts Analyst hands to ownership weekly.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

plt.rcParams.update({
    "figure.dpi": 110,
    "font.family": "DejaVu Sans",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "grid.alpha": 0.25,
})

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "incoming_inspections.csv"
REPORTS = ROOT / "reports"
CHARTS = REPORTS / "charts"


def load() -> pd.DataFrame:
    df = pd.read_csv(DATA, parse_dates=["received_date"])
    df["year_month"] = df["received_date"].dt.to_period("M").astype(str)
    return df


def supplier_scorecard(df: pd.DataFrame) -> pd.DataFrame:
    grp = df.groupby("supplier")
    out = pd.DataFrame({
        "lots_received":      grp.size(),
        "units_received":     grp["quantity"].sum(),
        "total_defects":      grp["defects_found"].sum(),
        "defect_rate_ppm":    (grp["defects_found"].sum() / grp["quantity"].sum() * 1e6).round(0),
        "on_time_rate":       grp["on_time"].mean().round(3),
        "avg_lead_time_days": grp["lead_time_days"].mean().round(1),
        "total_copq_usd":     grp["copq_usd"].sum().round(2),
        "spend_usd":          grp["lot_value"].sum().round(2),
    })
    out["copq_pct_of_spend"] = (out["total_copq_usd"] / out["spend_usd"] * 100).round(2)
    # Composite score: lower defect ppm + higher on-time = better.
    # Normalize each metric relative to the panel (0..1) and weight 60/40.
    max_ppm = out["defect_rate_ppm"].max()
    ppm_norm = 1 - (out["defect_rate_ppm"] / max_ppm) if max_ppm > 0 else 1.0
    ot_min, ot_max = out["on_time_rate"].min(), out["on_time_rate"].max()
    ontime_norm = ((out["on_time_rate"] - ot_min) / (ot_max - ot_min)
                   if ot_max > ot_min else 1.0)
    out["scorecard_index"] = (0.60 * ppm_norm + 0.40 * ontime_norm).round(3)
    out = out.sort_values("scorecard_index", ascending=False)
    out.to_csv(REPORTS / "supplier_scorecard.csv")
    return out


def monthly_trend(df: pd.DataFrame) -> pd.DataFrame:
    trend = (
        df.groupby(["year_month", "supplier"])
          .agg(defects=("defects_found", "sum"), units=("quantity", "sum"))
          .reset_index()
    )
    trend["ppm"] = (trend["defects"] / trend["units"] * 1e6).round(1)
    # Leave gaps as NaN rather than 0 — a month with no shipments is missing data,
    # not a zero-defect month, and the distinction matters for trend reading.
    pivot = trend.pivot(index="year_month", columns="supplier", values="ppm")
    pivot.to_csv(REPORTS / "monthly_defect_trend.csv")
    return pivot


def category_summary(df: pd.DataFrame) -> pd.DataFrame:
    out = (
        df.groupby("category")
          .agg(
              lots=("lot_id", "count"),
              units=("quantity", "sum"),
              defects=("defects_found", "sum"),
              copq=("copq_usd", "sum"),
          )
    )
    out["ppm"] = (out["defects"] / out["units"] * 1e6).round(0)
    out = out.sort_values("ppm", ascending=False)
    out.to_csv(REPORTS / "category_summary.csv")
    return out


def defect_type_pareto(df: pd.DataFrame) -> pd.DataFrame:
    """Pareto of defect types by frequency and associated COPQ."""
    defective = df[df["defect_type"].notna()]
    out = (
        defective.groupby("defect_type")
        .agg(lots=("lot_id", "count"), copq_usd=("copq_usd", "sum"))
        .sort_values("lots", ascending=False)
    )
    out["pct_of_defective_lots"] = (out["lots"] / out["lots"].sum() * 100).round(1)
    out["cum_pct_lots"] = out["pct_of_defective_lots"].cumsum().round(1)
    out["pct_of_defect_copq"] = (out["copq_usd"] / out["copq_usd"].sum() * 100).round(1)
    out.to_csv(REPORTS / "defect_type_pareto.csv")
    return out


def copq_summary(df: pd.DataFrame) -> pd.DataFrame:
    out = (
        df.groupby("disposition")
          .agg(lots=("lot_id", "count"), total_copq=("copq_usd", "sum"))
          .sort_values("total_copq", ascending=False)
    )
    out["pct_of_total_copq"] = (out["total_copq"] / out["total_copq"].sum() * 100).round(1)
    out.to_csv(REPORTS / "copq_summary.csv")
    return out


def chart_supplier_scorecard(scorecard: pd.DataFrame) -> None:
    fig, ax = plt.subplots(figsize=(9, 5.5))
    colors = ["#2E7D32" if s > 0.7 else "#F9A825" if s > 0.45 else "#C62828"
              for s in scorecard["scorecard_index"]]
    bars = ax.barh(scorecard.index[::-1], scorecard["scorecard_index"][::-1], color=colors[::-1])
    ax.set_xlabel("Composite Scorecard Index (0–1)")
    ax.set_title("Supplier Performance Scorecard\n(60% quality · 40% on-time delivery)",
                 fontweight="bold", loc="left")
    ax.set_xlim(0, 1)
    for bar, val in zip(bars, scorecard["scorecard_index"][::-1]):
        ax.text(val + 0.01, bar.get_y() + bar.get_height() / 2,
                f"{val:.2f}", va="center", fontsize=9)
    plt.tight_layout()
    plt.savefig(CHARTS / "supplier_scorecard.png", bbox_inches="tight")
    plt.close()


def chart_defect_trend(pivot: pd.DataFrame, scorecard: pd.DataFrame) -> None:
    fig, ax = plt.subplots(figsize=(11, 5.5))
    # Show the 5 worst suppliers (most actionable)
    worst = scorecard.tail(5).index.tolist()
    for sup in worst:
        if sup in pivot.columns:
            ax.plot(pivot.index, pivot[sup], marker="o", markersize=4,
                    linewidth=1.6, label=sup)
    ax.set_ylabel("Defect Rate (PPM)")
    ax.set_title("Monthly Defect-Rate Trend — Bottom 5 Suppliers",
                 fontweight="bold", loc="left")
    ax.tick_params(axis="x", rotation=45)
    ax.legend(loc="upper left", fontsize=8, frameon=False)
    plt.tight_layout()
    plt.savefig(CHARTS / "defect_trend.png", bbox_inches="tight")
    plt.close()


def chart_copq_pareto(df: pd.DataFrame) -> None:
    by_sup = df.groupby("supplier")["copq_usd"].sum().sort_values(ascending=False)
    cum_pct = (by_sup.cumsum() / by_sup.sum() * 100)
    fig, ax1 = plt.subplots(figsize=(10, 5.5))
    bars = ax1.bar(by_sup.index, by_sup.values, color="#1565C0", alpha=0.85)
    ax1.set_ylabel("Cost of Poor Quality (USD)")
    ax1.tick_params(axis="x", rotation=40)
    for label in ax1.get_xticklabels():
        label.set_horizontalalignment("right")
    ax2 = ax1.twinx()
    ax2.plot(by_sup.index, cum_pct, color="#C62828", marker="o", linewidth=2)
    ax2.set_ylabel("Cumulative %", color="#C62828")
    ax2.axhline(80, color="#C62828", linestyle="--", linewidth=0.8, alpha=0.6)
    ax2.set_ylim(0, 110)
    ax2.grid(False)
    plt.title("Pareto: 80% of COPQ comes from a handful of suppliers",
              fontweight="bold", loc="left")
    plt.tight_layout()
    plt.savefig(CHARTS / "copq_pareto.png", bbox_inches="tight")
    plt.close()


def chart_defect_type_pareto(defect_pareto: pd.DataFrame) -> None:
    fig, ax1 = plt.subplots(figsize=(10, 5.5))
    bars = ax1.bar(defect_pareto.index, defect_pareto["lots"], color="#37474F", alpha=0.85)
    ax1.set_ylabel("Defective Lots")
    ax1.tick_params(axis="x", rotation=30)
    for label in ax1.get_xticklabels():
        label.set_horizontalalignment("right")
    ax2 = ax1.twinx()
    ax2.plot(defect_pareto.index, defect_pareto["cum_pct_lots"],
             color="#C62828", marker="o", linewidth=2)
    ax2.set_ylabel("Cumulative %", color="#C62828")
    ax2.axhline(80, color="#C62828", linestyle="--", linewidth=0.8, alpha=0.6)
    ax2.set_ylim(0, 110)
    ax2.grid(False)
    plt.title("Pareto of defect types — dimensional + surface drive most lots",
              fontweight="bold", loc="left")
    plt.tight_layout()
    plt.savefig(CHARTS / "defect_type_pareto.png", bbox_inches="tight")
    plt.close()


def chart_disposition_mix(df: pd.DataFrame) -> None:
    mix = df.groupby(["year_month", "disposition"]).size().unstack(fill_value=0)
    mix_pct = mix.div(mix.sum(axis=1), axis=0) * 100
    fig, ax = plt.subplots(figsize=(11, 5.5))
    palette = {"Accept": "#2E7D32", "Use-as-is": "#9CCC65",
               "Rework": "#FBC02D", "Return": "#EF6C00", "Scrap": "#C62828"}
    cols = [c for c in ["Accept", "Use-as-is", "Rework", "Return", "Scrap"] if c in mix_pct.columns]
    ax.stackplot(mix_pct.index, [mix_pct[c] for c in cols],
                 labels=cols, colors=[palette[c] for c in cols], alpha=0.92)
    ax.set_ylim(0, 100)
    ax.set_ylabel("Share of Lots (%)")
    ax.set_title("Disposition Mix Over Time", fontweight="bold", loc="left")
    ax.legend(loc="lower right", fontsize=8, frameon=False, ncol=5)
    ax.tick_params(axis="x", rotation=45)
    plt.tight_layout()
    plt.savefig(CHARTS / "disposition_mix.png", bbox_inches="tight")
    plt.close()


def main() -> None:
    REPORTS.mkdir(exist_ok=True)
    CHARTS.mkdir(parents=True, exist_ok=True)
    df = load()

    print(f"Loaded {len(df):,} inspection records covering "
          f"{df['received_date'].min().date()} → {df['received_date'].max().date()}.\n")

    sc = supplier_scorecard(df)
    print("Top 3 suppliers (composite index):")
    print(sc[["defect_rate_ppm", "on_time_rate", "scorecard_index"]].head(3), "\n")
    print("Bottom 3 suppliers (composite index):")
    print(sc[["defect_rate_ppm", "on_time_rate", "scorecard_index"]].tail(3), "\n")

    pivot = monthly_trend(df)
    cs = category_summary(df)
    print("Worst part categories by PPM:")
    print(cs.head(3), "\n")

    cq = copq_summary(df)
    print(f"Total cost of poor quality: ${cq['total_copq'].sum():,.2f}")
    print("Disposition mix by COPQ share:")
    print(cq, "\n")

    dp = defect_type_pareto(df)
    print("Top defect types (share of defective lots):")
    print(dp[["lots", "pct_of_defective_lots", "cum_pct_lots"]].head(3), "\n")

    chart_supplier_scorecard(sc)
    chart_defect_trend(pivot, sc)
    chart_copq_pareto(df)
    chart_defect_type_pareto(dp)
    chart_disposition_mix(df)
    print(f"Charts written to {CHARTS}/")


if __name__ == "__main__":
    main()
