"""
Synthetic supplier-quality dataset generator.

Produces a realistic 24-month incoming-inspection dataset for an automotive
parts operation. The structure mirrors what you'd actually track:

    - Parts received with PO, supplier, category, value, mileage of receipt
    - Inspection results: pass / minor / major / critical defect
    - Disposition: accept / rework / return / scrap / use-as-is
    - Lead time and on-time delivery flags
    - Cost-of-poor-quality (COPQ) per failed lot

All names, suppliers, and part numbers are fictional. Values follow plausible
defect-rate distributions documented in AIAG and ASQ literature.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "data"

RNG = np.random.default_rng(42)

SUPPLIERS = [
    # (name, baseline defect rate, on-time rate, mean lead time days, price tier)
    ("Apex Driveline Components",  0.018, 0.94, 12, "A"),
    ("BrakeWright Industries",     0.011, 0.97,  9, "A"),
    ("Coastal Filtration Ltd.",    0.026, 0.88, 14, "B"),
    ("Diamond Bearings Co.",       0.009, 0.96,  7, "A"),
    ("Eastline Hose & Fittings",   0.034, 0.82, 18, "C"),
    ("Forge Metalworks",           0.022, 0.91, 11, "B"),
    ("Granite Gasket Group",       0.045, 0.78, 21, "C"),
    ("Heritage Electrical Supply", 0.014, 0.93, 10, "B"),
    ("Ironclad Fasteners",         0.007, 0.98,  6, "A"),
    ("Jet Stream Lubricants",      0.029, 0.86, 15, "B"),
]

CATEGORIES = [
    ("Brakes",       1.10),
    ("Suspension",   1.00),
    ("Filtration",   0.85),
    ("Electrical",   1.20),
    ("Fasteners",    0.70),
    ("Lubricants",   0.80),
    ("Bearings",     1.05),
    ("Gaskets",      1.30),
    ("Hoses",        1.15),
    ("Sensors",      1.40),
]

DEFECT_TYPES = [
    ("Dimensional out-of-spec",       0.27),
    ("Surface finish defect",          0.18),
    ("Material certification missing", 0.10),
    ("Wrong part shipped",             0.09),
    ("Damage in transit",              0.16),
    ("Contamination / cleanliness",    0.08),
    ("Functional test failure",        0.12),
]

DISPOSITION_RULES = {
    # severity -> distribution over (Accept, Rework, Return, Scrap, Use-as-is)
    "minor":    [0.55, 0.25, 0.10, 0.02, 0.08],
    "major":    [0.05, 0.40, 0.40, 0.10, 0.05],
    "critical": [0.00, 0.05, 0.55, 0.40, 0.00],
}
DISPOSITIONS = ["Accept", "Rework", "Return", "Scrap", "Use-as-is"]

START = datetime(2024, 1, 1)
MONTHS = 24


def _supplier_drift(month_idx: int, supplier_idx: int) -> float:
    """Add seasonality + a couple of intentional supplier-quality events."""
    seasonal = 0.10 * np.sin(2 * np.pi * month_idx / 12)
    drift = 0.0
    # Granite Gasket gets worse in months 6-12 then recovers
    if supplier_idx == 6 and 6 <= month_idx <= 12:
        drift += 0.40 * np.exp(-((month_idx - 9) ** 2) / 6)
    # Coastal Filtration improves after corrective-action in month 14
    if supplier_idx == 2 and month_idx >= 14:
        drift -= 0.35
    return seasonal + drift


def generate(n_lots: int = 4800, out_dir: Path = DEFAULT_OUT) -> pd.DataFrame:
    rows = []
    for lot_id in range(1, n_lots + 1):
        month_offset = RNG.integers(0, MONTHS)
        day_offset = RNG.integers(0, 28)
        received = START + timedelta(days=30 * int(month_offset) + int(day_offset))

        sup_idx = RNG.integers(0, len(SUPPLIERS))
        supplier, base_rate, on_time, mean_lt, tier = SUPPLIERS[sup_idx]
        category, cat_mult = CATEGORIES[RNG.integers(0, len(CATEGORIES))]

        qty = int(RNG.integers(20, 1500))
        unit_cost = float(RNG.uniform(2.50, 380.0))
        if tier == "A":
            unit_cost *= 1.15
        elif tier == "C":
            unit_cost *= 0.85
        lot_value = qty * unit_cost

        drift = _supplier_drift(month_offset, sup_idx)
        effective_rate = max(0.001, base_rate * cat_mult * (1.0 + drift))
        defects = int(RNG.binomial(qty, effective_rate))
        defect_rate_ppm = (defects / qty) * 1_000_000 if qty else 0.0

        # severity rolls up from defect count + category sensitivity
        if defects == 0:
            severity = "none"
        else:
            sev_roll = RNG.random()
            if category in ("Brakes", "Sensors", "Electrical"):
                # safety-critical -> bias toward major/critical
                thresholds = (0.45, 0.85)
            else:
                thresholds = (0.65, 0.93)
            if sev_roll < thresholds[0]:
                severity = "minor"
            elif sev_roll < thresholds[1]:
                severity = "major"
            else:
                severity = "critical"

        if severity == "none":
            disposition = "Accept"
            defect_type = None
        else:
            disposition = RNG.choice(DISPOSITIONS, p=DISPOSITION_RULES[severity])
            dt_idx = RNG.choice(
                len(DEFECT_TYPES),
                p=[p for _, p in DEFECT_TYPES],
            )
            defect_type = DEFECT_TYPES[dt_idx][0]

        # COPQ: rework=10% lot value, return=5% (freight+admin), scrap=100%
        copq_map = {
            "Accept": 0.0,
            "Use-as-is": 0.02 * lot_value,
            "Rework": 0.10 * lot_value,
            "Return": 0.05 * lot_value,
            "Scrap": 1.00 * lot_value,
        }
        copq = copq_map[disposition]

        lead_time = max(1, int(RNG.normal(mean_lt, 2.5)))
        on_time_flag = RNG.random() < on_time

        rows.append({
            "lot_id": f"L{lot_id:06d}",
            "received_date": received.date().isoformat(),
            "supplier": supplier,
            "supplier_tier": tier,
            "category": category,
            "part_number": f"P{RNG.integers(10000, 99999)}",
            "quantity": qty,
            "unit_cost": round(unit_cost, 2),
            "lot_value": round(lot_value, 2),
            "defects_found": defects,
            "defect_rate_ppm": round(defect_rate_ppm, 1),
            "severity": severity,
            "defect_type": defect_type,
            "disposition": disposition,
            "lead_time_days": lead_time,
            "on_time": on_time_flag,
            "copq_usd": round(copq, 2),
        })

    # Stable sort on (date, lot_id) so re-runs produce byte-identical CSV.
    df = (pd.DataFrame(rows)
            .sort_values(["received_date", "lot_id"], kind="mergesort")
            .reset_index(drop=True))
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "incoming_inspections.csv"
    df.to_csv(out_path, index=False)
    print(f"Wrote {len(df):,} inspection records to {out_path}")
    return df


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=4800)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    generate(args.n, args.out)
