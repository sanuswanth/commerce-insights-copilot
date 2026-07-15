from __future__ import annotations

import random
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Dict, List, Tuple


CATEGORIES: Dict[str, List[str]] = {
    "Electronics": [
        "Noise-Cancel Headphones",
        "Smartwatch Pro",
        "Wireless Mouse",
        "4K Monitor",
        "Portable SSD",
        "Bluetooth Speaker",
    ],
    "Apparel": [
        "Performance T-Shirt",
        "Everyday Hoodie",
        "Trail Running Shoes",
        "Stretch Jeans",
        "Athleisure Joggers",
        "Lightweight Jacket",
    ],
    "Home": [
        "Air Purifier",
        "Ceramic Cookware Set",
        "Memory Foam Pillow",
        "Robot Vacuum",
        "Desk Lamp",
        "Storage Organizer",
    ],
    "Beauty": [
        "Vitamin C Serum",
        "Hydrating Cleanser",
        "SPF 50 Sunscreen",
        "Repair Hair Mask",
        "Overnight Moisturizer",
        "Matte Lip Kit",
    ],
    "Sports": [
        "Yoga Mat",
        "Adjustable Dumbbells",
        "Cycling Helmet",
        "Resistance Bands",
        "Protein Shaker",
        "Sports Bottle",
    ],
}


def _round_money(value: float) -> float:
    return round(max(value, 0.0), 2)


def _seasonality_multiplier(category: str, day: date) -> float:
    mult = 1.0
    if day.weekday() in (5, 6):
        if category in {"Electronics", "Home", "Sports"}:
            mult *= 1.14
        if category in {"Apparel", "Beauty"}:
            mult *= 1.07
    if day.month in (11, 12):
        if category in {"Electronics", "Apparel", "Beauty"}:
            mult *= 1.22
    if day.month in (6, 7, 8) and category == "Sports":
        mult *= 1.16
    if day.month in (1, 2) and category == "Home":
        mult *= 1.09
    return mult


def _product_base_profile(rng: random.Random) -> Tuple[float, float, float, float]:
    # demand, unit price, discount ratio, cogs ratio
    demand = rng.uniform(4, 35)
    price = rng.uniform(18, 650)
    discount_ratio = rng.uniform(0.03, 0.18)
    cogs_ratio = rng.uniform(0.35, 0.67)
    return demand, price, discount_ratio, cogs_ratio


def seed_if_empty(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM gold_category_product_sales_agg")
    existing = int(cur.fetchone()[0])
    if existing > 0:
        return

    rng = random.Random(42)
    tenants = list(range(1001, 1013))
    end_day = date.today()
    start_day = end_day - timedelta(days=420)

    product_profiles: Dict[Tuple[int, str, str], Tuple[float, float, float, float]] = {}
    for tenant_id in tenants:
        for category_id, products in CATEGORIES.items():
            for product_id in products:
                profile = _product_base_profile(rng)
                # tenant/category skew
                demand, price, discount_ratio, cogs_ratio = profile
                demand *= rng.uniform(0.8, 1.5)
                price *= rng.uniform(0.9, 1.2)
                product_profiles[(tenant_id, category_id, product_id)] = (
                    demand,
                    price,
                    discount_ratio,
                    cogs_ratio,
                )

    product_rows = []
    category_agg = defaultdict(
        lambda: {
            "gross": 0.0,
            "net": 0.0,
            "units": 0,
            "refund": 0.0,
            "discount": 0.0,
            "cogs": 0.0,
            "margin": 0.0,
        }
    )

    day = start_day
    while day <= end_day:
        for tenant_id in tenants:
            tenant_mult = 0.82 + ((tenant_id % 7) * 0.07)
            trend_boost = 1.0 + (max((day - start_day).days, 0) / 900.0)

            for category_id, products in CATEGORIES.items():
                cat_mult = _seasonality_multiplier(category_id, day)
                for product_id in products:
                    demand, price, discount_ratio, cogs_ratio = product_profiles[
                        (tenant_id, category_id, product_id)
                    ]
                    noise = rng.gauss(1.0, 0.22)
                    demand_today = max(demand * tenant_mult * cat_mult * trend_boost * noise, 0.2)

                    units_sold = int(max(round(demand_today), 0))
                    gross = _round_money(units_sold * price)
                    discount = _round_money(gross * discount_ratio * rng.uniform(0.7, 1.2))
                    refund = _round_money(
                        gross * rng.uniform(0.01, 0.08) * (1.2 if day.weekday() == 0 else 1.0)
                    )
                    net = _round_money(gross - discount - refund)
                    cogs = _round_money(gross * cogs_ratio)
                    margin = _round_money(net - cogs)

                    as_of_ts = datetime.combine(day + timedelta(days=1), datetime.min.time())

                    product_rows.append(
                        (
                            tenant_id,
                            day.isoformat(),
                            category_id,
                            product_id,
                            "ALL",
                            "ALL",
                            "USD",
                            gross,
                            net,
                            units_sold,
                            refund,
                            discount,
                            cogs,
                            margin,
                            as_of_ts.isoformat(timespec="seconds"),
                            None,
                            0,
                        )
                    )

                    key = (tenant_id, day.isoformat(), category_id, "ALL", "ALL", "USD")
                    agg = category_agg[key]
                    agg["gross"] += gross
                    agg["net"] += net
                    agg["units"] += units_sold
                    agg["refund"] += refund
                    agg["discount"] += discount
                    agg["cogs"] += cogs
                    agg["margin"] += margin

        day += timedelta(days=1)

    category_rows = []
    for (tenant_id, dt, category_id, channel_id, location_id, currency), agg in category_agg.items():
        as_of_ts = datetime.fromisoformat(dt) + timedelta(days=1)
        category_rows.append(
            (
                tenant_id,
                dt,
                category_id,
                channel_id,
                location_id,
                currency,
                _round_money(agg["gross"]),
                _round_money(agg["net"]),
                int(agg["units"]),
                _round_money(agg["refund"]),
                _round_money(agg["discount"]),
                _round_money(agg["cogs"]),
                _round_money(agg["margin"]),
                as_of_ts.isoformat(timespec="seconds"),
                None,
                0,
            )
        )

    cur.executemany(
        """
        INSERT INTO gold_category_product_sales_agg (
          tenant_id, dt, category_id, product_id, channel_id, location_id, currency,
          gross_sales_amt, net_sales_amt, units_sold, refund_amt, discount_amt,
          cogs_amt, gross_margin_amt, as_of_ts, model_version, is_forecast
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        product_rows,
    )

    cur.executemany(
        """
        INSERT INTO gold_category_sales_agg (
          tenant_id, dt, category_id, channel_id, location_id, currency,
          gross_sales_amt, net_sales_amt, units_sold, refund_amt, discount_amt,
          cogs_amt, gross_margin_amt, as_of_ts, model_version, is_forecast
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        category_rows,
    )

    conn.commit()
