"""Tests for the supplier-quality analytics pipeline.

Covers the math that a stakeholder relies on: COPQ rollups, defect-rate PPM,
disposition mapping, scorecard normalization, and Pareto cumulative shares.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import analyze  # noqa: E402
import generate_data  # noqa: E402


@pytest.fixture(scope="module")
def tmp_reports(tmp_path_factory):
    """Redirect analyze module outputs into a tmp dir so tests never clobber
    the canonical reports/ directory committed to the repo."""
    out = tmp_path_factory.mktemp("reports")
    (out / "charts").mkdir()
    analyze.REPORTS = out
    analyze.CHARTS = out / "charts"
    return out


@pytest.fixture(scope="module")
def df(tmp_reports) -> pd.DataFrame:
    """Generate a fresh deterministic dataset for the test session."""
    generate_data.RNG = np.random.default_rng(42)
    out = tmp_reports / "data"
    out.mkdir(exist_ok=True)
    df = generate_data.generate(n_lots=1200, out_dir=out)
    df["received_date"] = pd.to_datetime(df["received_date"])
    df["year_month"] = df["received_date"].dt.to_period("M").astype(str)
    return df


def test_deterministic_generation(tmp_path):
    generate_data.RNG = np.random.default_rng(42)
    a = generate_data.generate(n_lots=300, out_dir=tmp_path / "a")
    generate_data.RNG = np.random.default_rng(42)
    b = generate_data.generate(n_lots=300, out_dir=tmp_path / "b")
    pd.testing.assert_frame_equal(a, b)


def test_defects_never_exceed_quantity(df):
    assert (df["defects_found"] <= df["quantity"]).all()


def test_ppm_matches_defects_over_qty(df):
    expected = (df["defects_found"] / df["quantity"] * 1_000_000).round(1)
    assert (df["defect_rate_ppm"] - expected).abs().max() < 0.5


def test_copq_charge_per_disposition(df):
    """COPQ for each disposition should match the documented rate × lot_value."""
    rates = {"Accept": 0.0, "Use-as-is": 0.02, "Return": 0.05,
             "Rework": 0.10, "Scrap": 1.00}
    for disp, rate in rates.items():
        sub = df[df["disposition"] == disp]
        if sub.empty:
            continue
        expected = (sub["lot_value"] * rate).round(2)
        diff = (sub["copq_usd"] - expected).abs()
        assert diff.max() < 0.011, f"COPQ rate broken for {disp}"


def test_no_defect_lots_are_accepted(df):
    """Severity 'none' must always be Accepted (the rule used by generation)."""
    none_lots = df[df["severity"] == "none"]
    assert (none_lots["disposition"] == "Accept").all()
    assert (none_lots["copq_usd"] == 0).all()


def test_scorecard_index_bounded_0_1(df):
    sc = analyze.supplier_scorecard(df)
    assert sc["scorecard_index"].between(0, 1).all()


def test_scorecard_orders_high_to_low(df):
    sc = analyze.supplier_scorecard(df)
    assert sc["scorecard_index"].is_monotonic_decreasing


def test_copq_summary_pcts_sum_to_100(df):
    cq = analyze.copq_summary(df)
    assert abs(cq["pct_of_total_copq"].sum() - 100.0) < 0.2


def test_category_ppm_matches_groupby(df):
    cs = analyze.category_summary(df)
    expected = (cs["defects"] / cs["units"] * 1_000_000).round(0)
    assert (cs["ppm"] - expected).abs().max() < 0.5


def test_defect_type_pareto_cumulative_reaches_100(df):
    dp = analyze.defect_type_pareto(df)
    assert dp["cum_pct_lots"].iloc[-1] == pytest.approx(100.0, abs=0.2)
    assert dp["lots"].is_monotonic_decreasing


def test_monthly_trend_has_no_inf(df):
    pivot = analyze.monthly_trend(df)
    assert not np.isinf(pivot.fillna(0).values).any()


def test_on_time_rate_in_unit_interval(df):
    sc = analyze.supplier_scorecard(df)
    assert sc["on_time_rate"].between(0, 1).all()
