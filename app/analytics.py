from __future__ import annotations

import copy
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from threading import Lock
from typing import Any, Dict, List

import sqlite3


TIMEFRAME_DAYS = {
    "week": 7,
    "month": 30,
    "year": 365,
}

_QUERY_CACHE_TTL_SECONDS = 90
_QUERY_CACHE_LOCK = Lock()
_QUERY_CACHE: Dict[str, tuple[float, Any]] = {}


def _parse_date(value: str) -> date:
    return datetime.fromisoformat(value).date()


def _cache_key(*parts: Any) -> str:
    return "|".join(str(p) for p in parts)


def _cache_get(key: str) -> Any | None:
    now = time.time()
    with _QUERY_CACHE_LOCK:
        entry = _QUERY_CACHE.get(key)
        if not entry:
            return None
        ts, value = entry
        if now - ts > _QUERY_CACHE_TTL_SECONDS:
            _QUERY_CACHE.pop(key, None)
            return None
        return copy.deepcopy(value)


def _cache_set(key: str, value: Any) -> None:
    with _QUERY_CACHE_LOCK:
        _QUERY_CACHE[key] = (time.time(), copy.deepcopy(value))


def _resolve_latest_date(conn: sqlite3.Connection, tenant_id: int) -> date:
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
    return _parse_date(row["max_dt"])


def _resolve_as_of(conn: sqlite3.Connection, tenant_id: int, as_of: str | None) -> date:
    max_dt = _resolve_latest_date(conn, tenant_id)
    if not as_of:
        return max_dt

    requested = _parse_date(as_of)
    if requested > max_dt:
        return max_dt
    return requested


def _resolve_window(
    conn: sqlite3.Connection,
    tenant_id: int,
    timeframe: str,
    as_of: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[date, date]:
    if timeframe == "custom":
        if not start_date or not end_date:
            raise ValueError("start_date and end_date are required when timeframe=custom")
        start_dt = _parse_date(start_date)
        end_dt = _parse_date(end_date)
        if start_dt > end_dt:
            raise ValueError("start_date must be <= end_date")
        max_dt = _resolve_latest_date(conn, tenant_id)
        if start_dt > max_dt:
            raise ValueError("start_date is beyond available data range")
        if end_dt > max_dt:
            end_dt = max_dt
        return start_dt, end_dt

    if timeframe not in TIMEFRAME_DAYS:
        raise ValueError(f"timeframe must be one of: {', '.join(list(TIMEFRAME_DAYS) + ['custom'])}")

    as_of_dt = _resolve_as_of(conn, tenant_id, as_of)
    days = TIMEFRAME_DAYS[timeframe]
    start_dt = as_of_dt - timedelta(days=days - 1)
    return start_dt, as_of_dt


def get_tenants(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT DISTINCT tenant_id
        FROM gold_category_product_sales_agg
        ORDER BY tenant_id
        """
    )
    return [
        {"tenant_id": int(row["tenant_id"]), "tenant_name": f"Tenant {int(row['tenant_id'])}"}
        for row in cur.fetchall()
    ]


def get_categories(conn: sqlite3.Connection, tenant_id: int) -> List[str]:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT DISTINCT category_id
        FROM gold_category_product_sales_agg
        WHERE tenant_id = ? AND is_forecast = 0
        ORDER BY category_id
        """,
        (tenant_id,),
    )
    return [str(row["category_id"]) for row in cur.fetchall()]


def get_top_products(
    conn: sqlite3.Connection,
    tenant_id: int,
    timeframe: str = "month",
    as_of: str | None = None,
    top_n: int = 5,
    category_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> Dict[str, Any]:
    cache_key = _cache_key(
        "top",
        tenant_id,
        timeframe,
        as_of,
        top_n,
        category_id,
        start_date,
        end_date,
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    selected_category = category_id if category_id and category_id != "ALL" else None
    start_dt, end_dt = _resolve_window(
        conn=conn,
        tenant_id=tenant_id,
        timeframe=timeframe,
        as_of=as_of,
        start_date=start_date,
        end_date=end_date,
    )

    cur = conn.cursor()
    params: list[Any] = [tenant_id, start_dt.isoformat(), end_dt.isoformat()]
    category_clause = ""
    if selected_category:
        category_clause = " AND category_id = ? "
        params.append(selected_category)

    cur.execute(
        f"""
        SELECT
            category_id,
            product_id,
            SUM(gross_sales_amt) AS gross_sales_amt,
            SUM(net_sales_amt) AS net_sales_amt,
            SUM(units_sold) AS units_sold,
            SUM(refund_amt) AS refund_amt,
            SUM(discount_amt) AS discount_amt,
            SUM(COALESCE(cogs_amt, 0)) AS cogs_amt,
            SUM(COALESCE(gross_margin_amt, 0)) AS gross_margin_amt
        FROM gold_category_product_sales_agg
        WHERE tenant_id = ?
          AND is_forecast = 0
          AND dt BETWEEN ? AND ?
          {category_clause}
        GROUP BY category_id, product_id
        """,
        tuple(params),
    )

    by_category: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in cur.fetchall():
        by_category[row["category_id"]].append(
            {
                "product_id": row["product_id"],
                "gross_sales_amt": round(float(row["gross_sales_amt"] or 0.0), 2),
                "net_sales_amt": round(float(row["net_sales_amt"] or 0.0), 2),
                "units_sold": int(row["units_sold"] or 0),
                "refund_amt": round(float(row["refund_amt"] or 0.0), 2),
                "discount_amt": round(float(row["discount_amt"] or 0.0), 2),
                "cogs_amt": round(float(row["cogs_amt"] or 0.0), 2),
                "gross_margin_amt": round(float(row["gross_margin_amt"] or 0.0), 2),
            }
        )

    categories = []
    for category_id, products in by_category.items():
        sorted_products = sorted(products, key=lambda x: x["net_sales_amt"], reverse=True)
        top_products = sorted_products[:top_n]
        category_totals = {
            "gross_sales_amt": round(sum(x["gross_sales_amt"] for x in sorted_products), 2),
            "net_sales_amt": round(sum(x["net_sales_amt"] for x in sorted_products), 2),
            "units_sold": sum(x["units_sold"] for x in sorted_products),
            "refund_amt": round(sum(x["refund_amt"] for x in sorted_products), 2),
            "discount_amt": round(sum(x["discount_amt"] for x in sorted_products), 2),
        }
        categories.append(
            {
                "category_id": category_id,
                "category_totals": category_totals,
                "top_products": top_products,
            }
        )

    categories.sort(key=lambda c: c["category_totals"]["net_sales_amt"], reverse=True)

    current_top_product = None
    for cat in categories:
        for p in cat["top_products"]:
            candidate = {"category_id": cat["category_id"], **p}
            if (current_top_product is None) or (
                candidate["net_sales_amt"] > current_top_product["net_sales_amt"]
            ):
                current_top_product = candidate

    result = {
        "tenant_id": tenant_id,
        "timeframe": timeframe,
        "selected_category": selected_category or "ALL",
        "date_range": {
            "start": start_dt.isoformat(),
            "end": end_dt.isoformat(),
            "as_of": end_dt.isoformat(),
        },
        "current_top_product": current_top_product,
        "category_breakdown": [
            {
                "category_id": cat["category_id"],
                "net_sales_amt": cat["category_totals"]["net_sales_amt"],
                "units_sold": cat["category_totals"]["units_sold"],
            }
            for cat in categories
        ],
        "categories": categories,
    }
    _cache_set(cache_key, result)
    return result


def get_period_net_sales(
    conn: sqlite3.Connection,
    tenant_id: int,
    start_dt: date,
    end_dt: date,
    category_id: str | None = None,
) -> float:
    cur = conn.cursor()
    params: list[Any] = [tenant_id, start_dt.isoformat(), end_dt.isoformat()]
    category_clause = ""
    if category_id and category_id != "ALL":
        category_clause = " AND category_id = ? "
        params.append(category_id)

    cur.execute(
        f"""
        SELECT SUM(net_sales_amt) AS net_sales
        FROM gold_category_sales_agg
        WHERE tenant_id = ?
          AND is_forecast = 0
          AND dt BETWEEN ? AND ?
          {category_clause}
        """,
        tuple(params),
    )
    row = cur.fetchone()
    return round(float((row["net_sales"] or 0.0) if row else 0.0), 2)


def get_period_growth(
    conn: sqlite3.Connection,
    tenant_id: int,
    timeframe: str,
    as_of: str | None = None,
    category_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> Dict[str, Any]:
    current_start, current_end = _resolve_window(
        conn=conn,
        tenant_id=tenant_id,
        timeframe=timeframe,
        as_of=as_of,
        start_date=start_date,
        end_date=end_date,
    )
    days = (current_end - current_start).days + 1
    prev_end = current_start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)

    current_net = get_period_net_sales(
        conn=conn,
        tenant_id=tenant_id,
        start_dt=current_start,
        end_dt=current_end,
        category_id=category_id,
    )
    previous_net = get_period_net_sales(
        conn=conn,
        tenant_id=tenant_id,
        start_dt=prev_start,
        end_dt=prev_end,
        category_id=category_id,
    )

    pct_change = None
    if previous_net > 0:
        pct_change = round(((current_net - previous_net) / previous_net) * 100.0, 2)

    return {
        "category_id": category_id or "ALL",
        "current_period": {
            "start": current_start.isoformat(),
            "end": current_end.isoformat(),
            "net_sales_amt": current_net,
        },
        "previous_period": {
            "start": prev_start.isoformat(),
            "end": prev_end.isoformat(),
            "net_sales_amt": previous_net,
        },
        "pct_change": pct_change,
    }


def _find_product_mention(conn: sqlite3.Connection, tenant_id: int, question: str) -> str | None:
    q = question.lower()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT DISTINCT product_id
        FROM gold_category_product_sales_agg
        WHERE tenant_id = ?
        """,
        (tenant_id,),
    )
    products = [str(row["product_id"]) for row in cur.fetchall()]
    matches = [p for p in products if p.lower() in q]
    if not matches:
        return None
    matches.sort(key=len, reverse=True)
    return matches[0]


def _product_metrics_for_period(
    conn: sqlite3.Connection,
    tenant_id: int,
    product_id: str,
    start_dt: date,
    end_dt: date,
    category_id: str | None = None,
) -> Dict[str, Any] | None:
    params: list[Any] = [tenant_id, product_id, start_dt.isoformat(), end_dt.isoformat()]
    category_clause = ""
    if category_id and category_id != "ALL":
        category_clause = " AND category_id = ? "
        params.append(category_id)

    cur = conn.cursor()
    cur.execute(
        f"""
        SELECT
          category_id,
          SUM(gross_sales_amt) AS gross_sales_amt,
          SUM(net_sales_amt) AS net_sales_amt,
          SUM(units_sold) AS units_sold,
          SUM(discount_amt) AS discount_amt,
          SUM(refund_amt) AS refund_amt
        FROM gold_category_product_sales_agg
        WHERE tenant_id = ?
          AND is_forecast = 0
          AND product_id = ?
          AND dt BETWEEN ? AND ?
          {category_clause}
        GROUP BY category_id
        ORDER BY net_sales_amt DESC
        LIMIT 1
        """,
        tuple(params),
    )
    row = cur.fetchone()
    if not row:
        return None

    gross = float(row["gross_sales_amt"] or 0.0)
    net = float(row["net_sales_amt"] or 0.0)
    units = int(row["units_sold"] or 0)
    discount = float(row["discount_amt"] or 0.0)
    refund = float(row["refund_amt"] or 0.0)
    avg_price = (net / units) if units > 0 else 0.0
    discount_rate = (discount / gross) if gross > 0 else 0.0
    refund_rate = (refund / gross) if gross > 0 else 0.0

    return {
        "product_id": product_id,
        "category_id": str(row["category_id"]),
        "gross_sales_amt": round(gross, 2),
        "net_sales_amt": round(net, 2),
        "units_sold": units,
        "discount_amt": round(discount, 2),
        "refund_amt": round(refund, 2),
        "avg_net_price": round(avg_price, 2),
        "discount_rate_pct": round(discount_rate * 100.0, 2),
        "refund_rate_pct": round(refund_rate * 100.0, 2),
    }


def _category_rank_and_benchmarks(
    conn: sqlite3.Connection,
    tenant_id: int,
    category_id: str,
    product_id: str,
    start_dt: date,
    end_dt: date,
) -> Dict[str, Any]:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
          product_id,
          SUM(net_sales_amt) AS net_sales_amt,
          SUM(units_sold) AS units_sold,
          SUM(gross_sales_amt) AS gross_sales_amt,
          SUM(discount_amt) AS discount_amt,
          SUM(refund_amt) AS refund_amt
        FROM gold_category_product_sales_agg
        WHERE tenant_id = ?
          AND is_forecast = 0
          AND category_id = ?
          AND dt BETWEEN ? AND ?
        GROUP BY product_id
        ORDER BY net_sales_amt DESC
        """,
        (tenant_id, category_id, start_dt.isoformat(), end_dt.isoformat()),
    )
    rows = cur.fetchall()
    if not rows:
        return {
            "rank": None,
            "total_products": 0,
            "avg_net_sales_amt": 0.0,
            "avg_units_sold": 0.0,
            "avg_discount_rate_pct": 0.0,
            "avg_refund_rate_pct": 0.0,
        }

    rank = None
    total = len(rows)
    sum_net = 0.0
    sum_units = 0
    sum_discount_rate = 0.0
    sum_refund_rate = 0.0

    for i, row in enumerate(rows, start=1):
        pid = str(row["product_id"])
        if pid == product_id and rank is None:
            rank = i
        gross = float(row["gross_sales_amt"] or 0.0)
        discount = float(row["discount_amt"] or 0.0)
        refund = float(row["refund_amt"] or 0.0)
        sum_net += float(row["net_sales_amt"] or 0.0)
        sum_units += int(row["units_sold"] or 0)
        sum_discount_rate += (discount / gross) if gross > 0 else 0.0
        sum_refund_rate += (refund / gross) if gross > 0 else 0.0

    return {
        "rank": rank,
        "total_products": total,
        "avg_net_sales_amt": round(sum_net / total, 2),
        "avg_units_sold": round(sum_units / total, 2),
        "avg_discount_rate_pct": round((sum_discount_rate / total) * 100.0, 2),
        "avg_refund_rate_pct": round((sum_refund_rate / total) * 100.0, 2),
    }


def _period_growth_pct(current_value: float, previous_value: float) -> float | None:
    if previous_value <= 0:
        return None
    return round(((current_value - previous_value) / previous_value) * 100.0, 2)


def get_copilot_product_context(
    conn: sqlite3.Connection,
    tenant_id: int,
    timeframe: str,
    category_id: str,
    question: str,
    top_data: Dict[str, Any],
    chat_history: List[Dict[str, str]] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    as_of: str | None = None,
) -> Dict[str, Any]:
    prior_user_text = " ".join(
        str(item.get("content", "")).strip()
        for item in (chat_history or [])[-8:]
        if isinstance(item, dict) and str(item.get("role", "")).strip().lower() == "user"
    ).strip()
    question_with_history = f"{prior_user_text} {question}".strip()
    cache_key = _cache_key(
        "copilot-context",
        tenant_id,
        timeframe,
        category_id,
        question_with_history[:800],
        start_date,
        end_date,
        as_of,
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    current_start, current_end = _resolve_window(
        conn=conn,
        tenant_id=tenant_id,
        timeframe=timeframe,
        as_of=as_of,
        start_date=start_date,
        end_date=end_date,
    )
    period_days = (current_end - current_start).days + 1
    prev_end = current_start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=period_days - 1)

    product_id = _find_product_mention(conn, tenant_id, question_with_history)
    if not product_id:
        top_product = top_data.get("current_top_product") or {}
        product_id = str(top_product.get("product_id") or "").strip() or None

    if not product_id:
        result = {
            "focus_product_id": None,
            "focus_category_id": category_id,
            "current_period": {"start": current_start.isoformat(), "end": current_end.isoformat()},
            "previous_period": {"start": prev_start.isoformat(), "end": prev_end.isoformat()},
        }
        _cache_set(cache_key, result)
        return result

    current_metrics = _product_metrics_for_period(
        conn=conn,
        tenant_id=tenant_id,
        product_id=product_id,
        start_dt=current_start,
        end_dt=current_end,
        category_id=category_id,
    )
    previous_metrics = _product_metrics_for_period(
        conn=conn,
        tenant_id=tenant_id,
        product_id=product_id,
        start_dt=prev_start,
        end_dt=prev_end,
        category_id=category_id,
    )

    if not current_metrics:
        result = {
            "focus_product_id": product_id,
            "focus_category_id": category_id,
            "current_period": {"start": current_start.isoformat(), "end": current_end.isoformat()},
            "previous_period": {"start": prev_start.isoformat(), "end": prev_end.isoformat()},
            "current_metrics": None,
            "previous_metrics": previous_metrics,
        }
        _cache_set(cache_key, result)
        return result

    focus_category = current_metrics["category_id"]
    rank_bench = _category_rank_and_benchmarks(
        conn=conn,
        tenant_id=tenant_id,
        category_id=focus_category,
        product_id=product_id,
        start_dt=current_start,
        end_dt=current_end,
    )

    previous_net = float((previous_metrics or {}).get("net_sales_amt") or 0.0)
    previous_units = float((previous_metrics or {}).get("units_sold") or 0.0)
    growth_net = _period_growth_pct(float(current_metrics["net_sales_amt"]), previous_net)
    growth_units = _period_growth_pct(float(current_metrics["units_sold"]), previous_units)

    result = {
        "focus_product_id": product_id,
        "focus_category_id": focus_category,
        "current_period": {"start": current_start.isoformat(), "end": current_end.isoformat()},
        "previous_period": {"start": prev_start.isoformat(), "end": prev_end.isoformat()},
        "current_metrics": current_metrics,
        "previous_metrics": previous_metrics,
        "growth_net_pct": growth_net,
        "growth_units_pct": growth_units,
        "category_rank": {
            "rank": rank_bench["rank"],
            "total_products": rank_bench["total_products"],
        },
        "category_benchmarks": {
            "avg_net_sales_amt": rank_bench["avg_net_sales_amt"],
            "avg_units_sold": rank_bench["avg_units_sold"],
            "avg_discount_rate_pct": rank_bench["avg_discount_rate_pct"],
            "avg_refund_rate_pct": rank_bench["avg_refund_rate_pct"],
        },
    }
    _cache_set(cache_key, result)
    return result
