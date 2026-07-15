from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import pstdev
from typing import Any, Dict, List, Tuple


MODEL_VERSION = "trend_weekday_v1"


def _parse_date(value: str) -> date:
    return datetime.fromisoformat(value).date()


def _resolve_as_of(conn: sqlite3.Connection, tenant_id: int, as_of: str | None) -> date:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT MAX(dt) AS max_dt
        FROM gold_category_product_sales_agg
        WHERE tenant_id = ? AND is_forecast = 0
        """,
        (tenant_id,),
    )
    row = cur.fetchone()
    if not row or not row["max_dt"]:
        raise ValueError(f"No historical data found for tenant_id={tenant_id}")
    max_dt = _parse_date(row["max_dt"])
    if as_of:
        requested = _parse_date(as_of)
        return requested if requested <= max_dt else max_dt
    return max_dt


def _linear_regression(y_values: List[float]) -> Tuple[float, float]:
    n = len(y_values)
    if n == 0:
        return 0.0, 0.0
    if n == 1:
        return y_values[0], 0.0

    sum_x = (n - 1) * n / 2.0
    sum_x2 = (n - 1) * n * (2 * n - 1) / 6.0
    sum_y = sum(y_values)
    sum_xy = sum(i * y for i, y in enumerate(y_values))
    denom = (n * sum_x2) - (sum_x * sum_x)
    if abs(denom) < 1e-9:
        return sum_y / n, 0.0

    slope = ((n * sum_xy) - (sum_x * sum_y)) / denom
    intercept = (sum_y - slope * sum_x) / n
    return intercept, slope


def _predict_series(
    series_dates: List[date], series_values: List[float], horizon_days: int
) -> Tuple[float, float]:
    n = len(series_values)
    if n == 0:
        return 0.0, 0.25
    if n < 14:
        avg = sum(series_values) / n
        return round(max(avg * horizon_days, 0.0), 2), 0.4

    intercept, slope = _linear_regression(series_values)

    weekday_ratios: Dict[int, List[float]] = defaultdict(list)
    for i, value in enumerate(series_values):
        baseline = max(intercept + slope * i, 1e-6)
        ratio = value / baseline
        weekday_ratios[series_dates[i].weekday()].append(ratio)

    weekday_factor = {
        d: (sum(vals) / len(vals)) if vals else 1.0 for d, vals in weekday_ratios.items()
    }

    default_weekday = 1.0
    if weekday_factor:
        default_weekday = sum(weekday_factor.values()) / len(weekday_factor)

    last_day = series_dates[-1]
    predicted_total = 0.0
    for step in range(1, horizon_days + 1):
        idx = n - 1 + step
        next_day = last_day + timedelta(days=step)
        base = max(intercept + slope * idx, 0.0)
        seasonal = weekday_factor.get(next_day.weekday(), default_weekday)
        pred = max(base * seasonal, 0.0)
        predicted_total += pred

    mean_val = sum(series_values) / n
    std_val = pstdev(series_values) if n > 1 else 0.0
    cv = (std_val / mean_val) if mean_val > 1e-6 else 1.0
    trend_mag = abs(slope) / (mean_val + 1e-6)
    confidence = max(0.25, min(0.95, 0.88 - (cv * 0.2) + (min(trend_mag, 0.4) * 0.08)))

    return round(predicted_total, 2), round(confidence, 3)


def generate_forecast(
    conn: sqlite3.Connection,
    tenant_id: int,
    horizon_days: int = 30,
    as_of: str | None = None,
    training_days: int = 240,
    top_n: int = 5,
    category_id: str | None = None,
) -> Dict[str, Any]:
    if horizon_days < 1 or horizon_days > 180:
        raise ValueError("horizon_days must be between 1 and 180")

    selected_category = category_id if category_id and category_id != "ALL" else None
    as_of_dt = _resolve_as_of(conn, tenant_id, as_of)
    training_start = as_of_dt - timedelta(days=training_days - 1)

    cur = conn.cursor()
    params: list[Any] = [tenant_id, training_start.isoformat(), as_of_dt.isoformat()]
    category_clause = ""
    if selected_category:
        category_clause = " AND category_id = ? "
        params.append(selected_category)

    cur.execute(
        f"""
        SELECT dt, category_id, product_id, SUM(net_sales_amt) AS net_sales_amt
        FROM gold_category_product_sales_agg
        WHERE tenant_id = ?
          AND is_forecast = 0
          AND dt BETWEEN ? AND ?
          {category_clause}
        GROUP BY dt, category_id, product_id
        ORDER BY dt ASC
        """,
        tuple(params),
    )
    rows = cur.fetchall()

    if not rows:
        raise ValueError(f"No data in training range for tenant_id={tenant_id}")

    date_list = [training_start + timedelta(days=i) for i in range(training_days)]
    series_by_key: Dict[Tuple[str, str], Dict[date, float]] = defaultdict(dict)
    for row in rows:
        dt = _parse_date(row["dt"])
        category_id = row["category_id"]
        product_id = row["product_id"]
        series_by_key[(category_id, product_id)][dt] = float(row["net_sales_amt"] or 0.0)

    category_map: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for (category_id, product_id), point_map in series_by_key.items():
        values = [point_map.get(d, 0.0) for d in date_list]
        forecast_total, confidence = _predict_series(date_list, values, horizon_days)
        recent_values = values[-horizon_days:] if len(values) >= horizon_days else values
        recent_total = round(sum(recent_values), 2)
        growth_pct = None
        if recent_total > 0:
            growth_pct = round(((forecast_total - recent_total) / recent_total) * 100.0, 2)

        category_map[category_id].append(
            {
                "product_id": product_id,
                "forecast_net_sales_amt": forecast_total,
                "recent_net_sales_amt": recent_total,
                "growth_pct": growth_pct,
                "confidence_score": confidence,
                "model_version": MODEL_VERSION,
            }
        )

    categories = []
    for category_id, products in category_map.items():
        ranked = sorted(products, key=lambda p: p["forecast_net_sales_amt"], reverse=True)
        top_products = ranked[:top_n]
        categories.append(
            {
                "category_id": category_id,
                "forecast_net_sales_amt": round(
                    sum(p["forecast_net_sales_amt"] for p in ranked), 2
                ),
                "top_products": top_products,
            }
        )

    categories.sort(key=lambda c: c["forecast_net_sales_amt"], reverse=True)

    return {
        "tenant_id": tenant_id,
        "selected_category": selected_category or "ALL",
        "as_of": as_of_dt.isoformat(),
        "horizon_days": horizon_days,
        "training_days": training_days,
        "model_version": MODEL_VERSION,
        "categories": categories,
    }
