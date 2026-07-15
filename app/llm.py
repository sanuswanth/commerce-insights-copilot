from __future__ import annotations

import json
import logging
import os
import socket
import time
from datetime import datetime
from threading import Lock
from typing import Any, Dict, List

from urllib import error, request


_OLLAMA_STATE_LOCK = Lock()
_OLLAMA_SKIP_UNTIL = 0.0
LOGGER = logging.getLogger("commerce_demo.llm")


def _ollama_cooldown_seconds() -> float:
    return float(os.getenv("OLLAMA_COOLDOWN_SECONDS", "20"))


def _ollama_is_temporarily_disabled() -> bool:
    with _OLLAMA_STATE_LOCK:
        return time.time() < _OLLAMA_SKIP_UNTIL


def _mark_ollama_failure() -> None:
    global _OLLAMA_SKIP_UNTIL
    with _OLLAMA_STATE_LOCK:
        _OLLAMA_SKIP_UNTIL = max(_OLLAMA_SKIP_UNTIL, time.time() + _ollama_cooldown_seconds())


def _mark_ollama_success() -> None:
    global _OLLAMA_SKIP_UNTIL
    with _OLLAMA_STATE_LOCK:
        _OLLAMA_SKIP_UNTIL = 0.0


def _contains_any(text: str, needles: list[str]) -> bool:
    lowered = text.lower()
    return any(n in lowered for n in needles)


def _is_campaign_request(question: str) -> bool:
    return _contains_any(
        question,
        [
            "campaign",
            "draft",
            "ad copy",
            "copy",
            "email",
            "sms",
            "promotion",
            "discount",
            "coupon",
            "social post",
            "creative",
            "headline",
            "subject line",
            "cta",
        ],
    )


def _is_growth_advice_request(question: str) -> bool:
    return _contains_any(
        question,
        [
            "increase sales",
            "improve sales",
            "boost sales",
            "grow sales",
            "sales ideas",
            "how to sell more",
            "drive sales",
        ],
    )


def _is_low_sales_request(question: str) -> bool:
    return _contains_any(
        question,
        [
            "low sales",
            "sales is low",
            "sales are low",
            "why is",
            "why are",
            "not selling",
            "drop in sales",
            "decline in sales",
        ],
    )


def _is_pricing_request(question: str) -> bool:
    return _contains_any(
        question,
        [
            "pricing strategy",
            "optimize pricing",
            "pricing",
            "price strategy",
            "discount strategy",
            "price test",
            "competit",
            "margin",
        ],
    )


def _is_forecast_request(question: str) -> bool:
    return _contains_any(
        question,
        [
            "forecast",
            "projected",
            "projection",
            "next month",
            "next week",
            "next quarter",
            "demand",
        ],
    )


def _is_category_performance_request(question: str) -> bool:
    return _contains_any(
        question,
        [
            "category performance",
            "not performing well",
            "not performing",
            "underperform",
            "performing poorly",
            "category is weak",
            "why is electronics",
            "why is category",
            "category trend",
            "performance of",
        ],
    )


def _detect_intent(question: str) -> str:
    if _is_pricing_request(question):
        return "pricing"
    if _is_low_sales_request(question):
        return "low_sales"
    if _is_category_performance_request(question):
        return "category_performance"
    if _is_growth_advice_request(question):
        return "growth"
    if _is_campaign_request(question):
        return "campaign"
    if _is_forecast_request(question):
        return "forecast"
    return "general"


def _is_affirmative_message(question: str) -> bool:
    normalized = " ".join(question.strip().lower().split())
    return normalized in {
        "yes",
        "y",
        "yeah",
        "yep",
        "sure",
        "ok",
        "okay",
        "go ahead",
        "please do",
        "do it",
        "sounds good",
    }


def _latest_role_text(chat_history: List[Dict[str, str]] | None, role: str) -> str:
    for item in reversed(chat_history or []):
        if not isinstance(item, dict):
            continue
        item_role = str(item.get("role", "")).strip().lower()
        if item_role != role:
            continue
        return str(item.get("content", "")).strip()
    return ""


def _latest_non_general_user_intent(chat_history: List[Dict[str, str]] | None) -> str:
    for item in reversed(chat_history or []):
        if not isinstance(item, dict):
            continue
        if str(item.get("role", "")).strip().lower() != "user":
            continue
        text = str(item.get("content", "")).strip()
        if not text:
            continue
        intent = _detect_intent(text)
        if intent != "general":
            return intent
    return "general"


def _effective_intent(question: str, chat_history: List[Dict[str, str]] | None = None) -> str:
    detected = _detect_intent(question)
    if detected != "general":
        return detected
    if not _is_affirmative_message(question):
        return detected

    last_assistant = _latest_role_text(chat_history, "assistant").lower()
    if "category recovery plan" in last_assistant:
        return "category_recovery_plan"
    if (
        "pricing test plan" in last_assistant
        or "pricing experiment plan" in last_assistant
        or "target prices and kpis" in last_assistant
    ):
        return "pricing_plan"
    if (
        "draft campaign" in last_assistant
        or "campaign copy" in last_assistant
        or "email, sms, and social" in last_assistant
    ):
        return "campaign"

    previous_user_intent = _latest_non_general_user_intent(chat_history)
    if previous_user_intent == "category_performance":
        return "category_recovery_plan"
    if previous_user_intent == "pricing":
        return "pricing_plan"
    if previous_user_intent in {"campaign", "growth", "low_sales"}:
        return "campaign"
    return previous_user_intent


def _follow_up_options(intent: str) -> List[str]:
    if intent == "campaign":
        return [
            "Which channel should I finalize first: email, SMS, or social?",
            "Do you want me to tailor this campaign for new customers, repeat buyers, or lapsed customers?",
            "Would you like a 2-week publishing calendar and budget split for this campaign?",
        ]
    if intent == "pricing":
        return [
            "Do you want a 2-week pricing test plan with exact price points and KPI thresholds?",
            "Should I draft a margin-safe discount matrix by product tier?",
            "Would you like me to prioritize which products to reprice first based on margin and demand?",
        ]
    if intent == "low_sales":
        return [
            "Would you like a 14-day recovery plan with daily targets for this product?",
            "Should I draft revised product page copy and offer messaging for this item?",
            "Do you want me to propose an inventory and promotion cadence to improve sell-through?",
        ]
    if intent == "category_performance":
        return [
            "Would you like a category recovery plan with weekly sales targets?",
            "Should I rank the top 3 actions by expected revenue impact for this category?",
            "Do you want me to draft a focused campaign for the lowest-performing product in this category?",
        ]
    if intent == "category_recovery_plan":
        return [
            "Do you want me to draft the exact Week 1 campaign copy for this recovery plan?",
            "Should I generate a daily KPI tracker template for this 2-week plan?",
            "Would you like product-level target units for the top 5 items in this category?",
        ]
    if intent == "pricing_plan":
        return [
            "Should I convert this into an exact day-by-day pricing test calendar?",
            "Would you like me to include stop-loss rules and rollback triggers for margin protection?",
            "Do you want campaign messaging aligned to each pricing test phase?",
        ]
    if intent == "forecast":
        return [
            "Would you like a weekly inventory plan based on this forecast?",
            "Should I identify which products need extra marketing budget next month?",
            "Do you want a risk list of forecasted products with high demand volatility?",
        ]
    if intent == "growth":
        return [
            "Would you like me to prioritize the highest-ROI action for this week?",
            "Should I draft campaign copy for email, SMS, and social for these actions?",
            "Do you want a 30-day execution plan with weekly checkpoints?",
        ]
    return [
        "Would you like me to break this into a 2-week execution plan?",
        "Should I focus next on pricing, promotion, or inventory actions?",
        "Do you want channel-specific recommendations for email, paid ads, and social?",
    ]


def _pick_non_repetitive_follow_up(
    intent: str, chat_history: List[Dict[str, str]] | None = None
) -> str:
    options = _follow_up_options(intent)
    prior_assistant_text = " ".join(
        str(item.get("content", "")).lower()
        for item in (chat_history or [])[-12:]
        if isinstance(item, dict) and str(item.get("role", "")).lower() == "assistant"
    )
    for option in options:
        if option.lower() not in prior_assistant_text:
            return option
    return options[0]


def _pick_focus_product(
    question: str,
    top_data: Dict[str, Any],
    forecast_data: Dict[str, Any],
) -> str:
    candidates: list[str] = []
    for cat in top_data.get("categories", []):
        for prod in cat.get("top_products", []):
            name = str(prod.get("product_id", "")).strip()
            if name and name not in candidates:
                candidates.append(name)

    for cat in forecast_data.get("categories", []):
        for prod in cat.get("top_products", []):
            name = str(prod.get("product_id", "")).strip()
            if name and name not in candidates:
                candidates.append(name)

    q = question.lower()
    # Prefer longest product name match for better specificity.
    for name in sorted(candidates, key=len, reverse=True):
        if name.lower() in q:
            return name

    current_top = top_data.get("current_top_product") or {}
    fallback_name = str(current_top.get("product_id", "")).strip()
    if fallback_name:
        return fallback_name

    if candidates:
        return candidates[0]
    return "your top product"


def _campaign_pack(product_name: str) -> tuple[str, list[str], str]:
    answer = (
        f"Absolutely. Here are 3 ready-to-use campaign drafts for {product_name}:\n"
        f"1. Email campaign: Subject: \"Limited-time offer on {product_name}\". "
        "Body: \"Top pick alert. Get 10% off this week only while inventory lasts.\" CTA: \"Shop now\".\n"
        f"2. SMS campaign: \"{product_name} is trending. Use code SAVE10 for 10% off through Sunday. Tap to buy.\".\n"
        f"3. Social campaign: \"Customer favorite {product_name} is on promo this week. "
        "Grab yours now before sizes run out.\" CTA: \"View deal\"."
    )
    suggestions = [
        f"Run a 7-day 10% promotion on {product_name} and cap discount usage to protect margins.",
        f"Create an A/B test with two ad creatives for {product_name} and keep the version with higher click-through.",
        f"Bundle {product_name} with a complementary item at a small discount to raise average order value.",
    ]
    follow_up = (
        "Which option should I draft in full first: email, SMS, or social? "
        "I can generate final copy and a posting schedule."
    )
    return answer, suggestions, follow_up


def _format_pct(value: Any) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{float(value):.2f}%"
    except Exception:
        return "N/A"


def _period_days_from_top_data(top_data: Dict[str, Any]) -> int:
    date_range = top_data.get("date_range") or {}
    start = str(date_range.get("start") or "").strip()
    end = str(date_range.get("end") or "").strip()
    if not start or not end:
        return 30
    try:
        start_dt = datetime.fromisoformat(start).date()
        end_dt = datetime.fromisoformat(end).date()
        days = (end_dt - start_dt).days + 1
        return max(days, 1)
    except Exception:
        return 30


def _category_recovery_plan_pack(
    category_id: str,
    top_data: Dict[str, Any],
    period_growth: Dict[str, Any] | None = None,
) -> tuple[str, list[str], str]:
    period_growth = period_growth or {}
    categories = top_data.get("categories", []) or []
    selected_category_obj: Dict[str, Any] | None = None
    if category_id != "ALL":
        for cat in categories:
            if str(cat.get("category_id")) == category_id:
                selected_category_obj = cat
                break
    if selected_category_obj is None and categories:
        selected_category_obj = categories[0]

    selected_category = str(
        (selected_category_obj or {}).get("category_id") or (category_id if category_id != "ALL" else "selected category")
    )
    top_products = (selected_category_obj or {}).get("top_products") or []
    leader = top_products[0] if top_products else None
    laggard = top_products[-1] if len(top_products) > 1 else (top_products[0] if top_products else None)

    current_net = float((period_growth.get("current_period") or {}).get("net_sales_amt") or 0.0)
    growth_pct = period_growth.get("pct_change")
    period_days = _period_days_from_top_data(top_data)
    weekly_baseline = (current_net * 7.0) / max(period_days, 1)
    week1_target = weekly_baseline * 1.04
    week2_target = weekly_baseline * 1.08
    expected_incremental = max((week1_target + week2_target) - (weekly_baseline * 2.0), 0.0)

    leader_name = str((leader or {}).get("product_id") or "your top product")
    laggard_name = str((laggard or {}).get("product_id") or leader_name)

    answer = (
        f"Yes. Here is a 2-week recovery plan for {selected_category}:\n"
        f"Week 1 target: ${week1_target:,.2f} net sales (about +4% versus current weekly run-rate). "
        f"Launch a focused offer on {laggard_name} and move it into high-visibility slots.\n"
        f"Week 2 target: ${week2_target:,.2f} net sales (about +8% versus run-rate). "
        f"Scale spend on winning creatives and bundle {laggard_name} with {leader_name}.\n"
        f"Expected 2-week incremental lift: about ${expected_incremental:,.2f}. "
        f"Current period trend is {_format_pct(growth_pct)}."
    )
    suggestions = [
        f"Run a 7-day promotion on {laggard_name} with a daily conversion target and pause if margin drops below threshold.",
        f"Shift 15-20% of paid budget to {selected_category} campaigns anchored by {leader_name} and monitor ROAS daily.",
        f"Create a bundle of {laggard_name} + {leader_name} and target a measurable attach-rate increase over the next 14 days.",
    ]
    follow_up = "Do you want me to draft the Week 1 email, SMS, and homepage copy for this recovery plan?"
    return answer, suggestions, follow_up


def _pricing_plan_pack(
    product_name: str,
    current_metrics: Dict[str, Any] | None = None,
    benchmarks: Dict[str, Any] | None = None,
    growth_net_pct: Any = None,
) -> tuple[str, list[str], str]:
    current_metrics = current_metrics or {}
    benchmarks = benchmarks or {}
    avg_price = float(current_metrics.get("avg_net_price") or 0.0)
    current_discount = float(current_metrics.get("discount_rate_pct") or 0.0)
    benchmark_discount = benchmarks.get("avg_discount_rate_pct")
    week1_price = avg_price * 0.97 if avg_price > 0 else 0.0
    week2_price = avg_price * 1.01 if avg_price > 0 else 0.0

    answer = (
        f"Yes. Here is a 2-week pricing test plan for {product_name}:\n"
        f"Week 1: test a 3% price reduction (${week1_price:,.2f}) on a controlled traffic segment and track conversion and margin dollars.\n"
        f"Week 2: keep the winning variant, then test a value-bundle offer with effective price around ${week2_price:,.2f}.\n"
        f"Guardrails: keep discount rate near {_format_pct(current_discount)}"
        + (
            f" (category average {_format_pct(benchmark_discount)}), "
            if benchmark_discount is not None
            else ", "
        )
        + f"and stop any variant that drops margin dollars for 2 straight days. Current net-sales growth is {_format_pct(growth_net_pct)}."
    )
    suggestions = [
        f"Run A/B pricing for {product_name} with clear stop-loss rules on margin and refunds.",
        f"Keep discount changes in 1-2% increments and evaluate results at the same day/time windows.",
        f"Pair pricing tests with updated product messaging so value perception improves along with conversion.",
    ]
    follow_up = "Should I convert this into a day-by-day test calendar with KPI thresholds?"
    return answer, suggestions, follow_up


def _humanize_item(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        product = item.get("product_id") or item.get("product") or item.get("sku")
        action = item.get("action") or item.get("recommendation") or item.get("suggestion")
        if product and action:
            text = f"For {product}, {str(action).strip()}"
            return text if text.endswith(".") else f"{text}."
        if action:
            text = str(action).strip()
            return text if text.endswith(".") else f"{text}."
        if product:
            return f"Focus on {product} with targeted pricing, placement, and promotion."
    text = str(item).strip()
    return text


def _normalize_text_items(raw_items: Any, limit: int) -> List[str]:
    if not isinstance(raw_items, list):
        return []

    cleaned: List[str] = []
    seen = set()
    for raw in raw_items:
        text = _humanize_item(raw)
        if not text:
            continue
        normalized_key = text.lower().strip()
        if normalized_key in seen:
            continue
        seen.add(normalized_key)
        cleaned.append(text)
        if len(cleaned) >= limit:
            break
    return cleaned


def _heuristic_actions(
    tenant_id: int,
    timeframe: str,
    category_id: str,
    top_data: Dict[str, Any],
    forecast_data: Dict[str, Any],
    period_growth: Dict[str, Any],
) -> Dict[str, Any]:
    categories = top_data.get("categories", [])
    top_category = categories[0] if categories else None
    top_product = top_category["top_products"][0] if top_category and top_category["top_products"] else None

    forecast_categories = forecast_data.get("categories", [])
    forecast_best = forecast_categories[0] if forecast_categories else None
    forecast_best_product = (
        forecast_best["top_products"][0] if forecast_best and forecast_best["top_products"] else None
    )

    growth_pct = period_growth.get("pct_change")
    growth_text = (
        f"{growth_pct}%"
        if growth_pct is not None
        else "N/A due to a zero baseline in the previous period"
    )

    scope_text = "all categories" if category_id == "ALL" else f"category {category_id}"
    summary_parts = [
        f"Tenant {tenant_id} insights for {scope_text} in the selected {timeframe} window.",
        (
            f"Top net-sales category in scope is {top_category['category_id']}."
            if top_category
            else "No category results were found for this filter."
        ),
        (
            f"Current leading product is {top_product['product_id']} with "
            f"${top_product['net_sales_amt']:,.2f} net sales."
            if top_product
            else "No top product was found in the selected window."
        ),
        (
            f"Forecast leader is {forecast_best_product['product_id']} in "
            f"{forecast_best['category_id']} with projected ${forecast_best_product['forecast_net_sales_amt']:,.2f}."
            if forecast_best and forecast_best_product
            else "Forecast results are currently unavailable."
        ),
        f"Recent period-over-period net sales change: {growth_text}.",
    ]

    actions = [
        "Increase safety stock for forecast-leading products and set replenishment reorder points 10-15% above median weekly demand.",
        "Bundle high-performing products with slower movers in the same category to lift attach rate and reduce dead stock.",
        "For categories with positive forecast growth, test a 3-5% price optimization window and monitor margin impact daily.",
        "Audit top products with high refund rates and improve listings, sizing details, or quality checks to protect net sales.",
        "Shift paid marketing budget toward categories with strongest forecast growth and highest gross margin contribution.",
    ]

    return {
        "provider": "heuristic",
        "model": "rule-based",
        "summary": " ".join(summary_parts),
        "actions": actions,
    }


def _compact_top_sales_context(
    top_data: Dict[str, Any], category_limit: int = 3, product_limit: int = 3
) -> List[Dict[str, Any]]:
    compact_categories: List[Dict[str, Any]] = []
    for category in (top_data.get("categories") or [])[:category_limit]:
        category_totals = category.get("category_totals") or {}
        products = []
        for product in (category.get("top_products") or [])[:product_limit]:
            products.append(
                {
                    "product_id": product.get("product_id"),
                    "net_sales_amt": product.get("net_sales_amt"),
                    "units_sold": product.get("units_sold"),
                    "refund_amt": product.get("refund_amt"),
                    "gross_margin_amt": product.get("gross_margin_amt"),
                }
            )
        compact_categories.append(
            {
                "category_id": category.get("category_id"),
                "category_net_sales_amt": category_totals.get("net_sales_amt"),
                "category_units_sold": category_totals.get("units_sold"),
                "top_products": products,
            }
        )
    return compact_categories


def _compact_forecast_context(
    forecast_data: Dict[str, Any], category_limit: int = 3, product_limit: int = 3
) -> List[Dict[str, Any]]:
    compact_categories: List[Dict[str, Any]] = []
    for category in (forecast_data.get("categories") or [])[:category_limit]:
        products = []
        for product in (category.get("top_products") or [])[:product_limit]:
            products.append(
                {
                    "product_id": product.get("product_id"),
                    "forecast_net_sales_amt": product.get("forecast_net_sales_amt"),
                    "growth_pct": product.get("growth_pct"),
                    "confidence_score": product.get("confidence_score"),
                }
            )
        compact_categories.append(
            {
                "category_id": category.get("category_id"),
                "forecast_net_sales_amt": category.get("forecast_net_sales_amt"),
                "top_products": products,
            }
        )
    return compact_categories


def _build_prompt(
    tenant_id: int,
    timeframe: str,
    horizon_days: int,
    category_id: str,
    top_data: Dict[str, Any],
    forecast_data: Dict[str, Any],
    period_growth: Dict[str, Any],
) -> tuple[str, str]:
    current_top = top_data.get("current_top_product") or {}
    compact_top_sales = _compact_top_sales_context(top_data)
    compact_forecast = _compact_forecast_context(forecast_data)
    payload = {
        "tenant_id": tenant_id,
        "timeframe": timeframe,
        "horizon_days": horizon_days,
        "category_scope": category_id,
        "date_range": top_data.get("date_range"),
        "period_growth": period_growth,
        "current_top_product": {
            "category_id": current_top.get("category_id"),
            "product_id": current_top.get("product_id"),
            "net_sales_amt": current_top.get("net_sales_amt"),
            "units_sold": current_top.get("units_sold"),
            "refund_amt": current_top.get("refund_amt"),
            "gross_margin_amt": current_top.get("gross_margin_amt"),
        },
        "top_sales": compact_top_sales,
        "forecast": compact_forecast,
    }

    context_json = json.dumps(payload, ensure_ascii=True)
    system_prompt = (
        "You are a retail analytics advisor for small and mid-size merchants. "
        "Be concise, practical, and action-oriented. "
        "Return only valid JSON."
    )
    user_prompt = (
        "Given the JSON context, provide explainability and tenant actions.\n"
        "Return strict JSON with keys: summary (string), actions (array of exactly 5 strings).\n"
        "Each action must be plain language for a business owner, no JSON-like keys.\n"
        "Keep actions specific, measurable, and product-level when possible.\n"
        f"Context: {context_json}"
    )
    return system_prompt, user_prompt


def _extract_json_object(text: str) -> str | None:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    return text[start : end + 1]


def _parse_model_json(raw_text: str) -> Dict[str, Any]:
    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict):
            return parsed
        raise ValueError("Model response JSON is not an object")
    except ValueError:
        wrapped = _extract_json_object(raw_text)
        if not wrapped:
            raise ValueError("Model response did not include a JSON object")
        parsed = json.loads(wrapped)
        if not isinstance(parsed, dict):
            raise ValueError("Extracted JSON is not an object")
        return parsed


def _ollama_chat_completion(
    system_prompt: str,
    user_prompt: str,
    model: str,
    base_url: str,
    timeout_s: float,
    chat_history: List[Dict[str, str]] | None = None,
) -> tuple[str | None, str | None]:
    try:
        messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
        for item in (chat_history or [])[-8:]:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "")).strip().lower()
            content = str(item.get("content", "")).strip()
            if role not in {"user", "assistant"} or not content:
                continue
            messages.append({"role": role, "content": content[:1200]})
        messages.append({"role": "user", "content": user_prompt})

        payload = json.dumps(
            {
                "model": model,
                "messages": messages,
                "stream": False,
                "format": "json",
                "keep_alive": os.getenv("OLLAMA_KEEP_ALIVE", "10m"),
                "options": {"temperature": 0.2},
            }
        ).encode("utf-8")
        req = request.Request(
            f"{base_url}/api/chat",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with request.urlopen(req, timeout=timeout_s) as resp:
            status_code = getattr(resp, "status", 200)
            if status_code >= 400:
                return None, f"Ollama chat HTTP status={status_code}"
            raw_body = resp.read().decode("utf-8")

        body = json.loads(raw_body)
        message = body.get("message", {})
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            return None, "Ollama chat returned empty assistant content"
        return content, None
    except error.HTTPError as exc:
        return None, f"Ollama chat HTTPError: {exc.code} {exc.reason}"
    except error.URLError as exc:
        return None, f"Ollama chat URLError: {exc.reason}"
    except socket.timeout:
        return None, f"Ollama chat timed out after {timeout_s}s"
    except ValueError as exc:
        return None, f"Ollama chat parse error: {exc}"
    except Exception as exc:
        return None, f"Ollama chat unexpected error: {exc.__class__.__name__}"


def _try_ollama(system_prompt: str, user_prompt: str) -> tuple[Dict[str, Any] | None, str | None]:
    if _ollama_is_temporarily_disabled():
        LOGGER.warning("ollama_insights_skipped reason=cooldown_active")
        return None, "Ollama temporarily disabled after recent failures"

    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    model = os.getenv("OLLAMA_MODEL", "llama3.1:8b")
    timeout_s = float(
        os.getenv("OLLAMA_INSIGHTS_TIMEOUT_SECONDS", os.getenv("OLLAMA_TIMEOUT_SECONDS", "25"))
    )

    started_at = time.perf_counter()
    raw, error_reason = _ollama_chat_completion(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        model=model,
        base_url=base_url,
        timeout_s=timeout_s,
    )
    elapsed_ms = (time.perf_counter() - started_at) * 1000.0
    if error_reason:
        _mark_ollama_failure()
        LOGGER.warning(
            "ollama_insights_failed model=%s timeout_s=%.1f elapsed_ms=%.1f reason=%s",
            model,
            timeout_s,
            elapsed_ms,
            error_reason,
        )
        return None, error_reason

    try:
        parsed = _parse_model_json(raw or "")
        summary = parsed.get("summary")
        actions = parsed.get("actions")
        if not isinstance(summary, str) or not isinstance(actions, list) or not actions:
            _mark_ollama_failure()
            return None, "Ollama JSON missing required keys: summary/actions"

        clean_actions = _normalize_text_items(actions, 5)
        if not clean_actions:
            _mark_ollama_failure()
            return None, "Ollama JSON actions list was empty after cleaning"

        _mark_ollama_success()
        LOGGER.info(
            "ollama_insights_success model=%s elapsed_ms=%.1f summary_chars=%s actions=%s",
            model,
            elapsed_ms,
            len(summary.strip()),
            len(clean_actions[:5]),
        )
        return (
            {
                "provider": "ollama",
                "model": model,
                "summary": summary.strip(),
                "actions": clean_actions[:5],
            },
            None,
        )
    except ValueError as exc:
        _mark_ollama_failure()
        return None, f"Ollama chat parse error: {exc}"
    except Exception as exc:
        _mark_ollama_failure()
        return None, f"Ollama chat unexpected error: {exc.__class__.__name__}"


def _build_chat_prompt(
    tenant_id: int,
    timeframe: str,
    horizon_days: int,
    category_id: str,
    question: str,
    top_data: Dict[str, Any],
    forecast_data: Dict[str, Any],
    period_growth: Dict[str, Any],
    chat_history: List[Dict[str, str]] | None = None,
    product_context: Dict[str, Any] | None = None,
) -> tuple[str, str]:
    intent = _effective_intent(question, chat_history)
    payload = {
        "tenant_id": tenant_id,
        "timeframe": timeframe,
        "horizon_days": horizon_days,
        "category_scope": category_id,
        "date_range": top_data.get("date_range"),
        "intent": intent,
        "period_growth": period_growth,
        "product_context": product_context or {},
        "top_sales": top_data.get("categories", [])[:5],
        "forecast": forecast_data.get("categories", [])[:5],
        "recent_conversation": (chat_history or [])[-8:],
    }
    context_json = json.dumps(payload, ensure_ascii=True)
    system_prompt = (
        "You are an expert commerce analytics copilot. "
        "Use only provided data, avoid hallucinations, and be practical. "
        "Do not repeat previous responses if the user asks a follow-up. "
        "Use the intent and product context to provide specific actions. "
        "Return only valid JSON."
    )
    user_prompt = (
        "Answer the tenant's question using only the provided context.\n"
        "If information is insufficient, say what is missing.\n"
        "Return strict JSON with keys:\n"
        "- answer (string)\n"
        "- suggestions (array of 3 plain-language product-level action sentences)\n"
        "- follow_up_question (string)\n"
        "Do not return structured objects in suggestions. Do not include keys like product_id/action.\n"
        "At least one suggestion should be a direct action such as a promotion, pricing test, or inventory move.\n"
        "For campaign requests, provide concrete draft content (headline/body/CTA) and do not ask again if they want campaign help.\n"
        "For pricing requests, include a test-based strategy with guardrails.\n"
        "For low-sales requests, include likely causes using available product metrics.\n"
        "For category-performance requests, explain if net sales are up/down versus previous period and mention top and lagging products.\n"
        "If the tenant confirms with a short reply like 'yes' or 'ok', continue the previously offered deliverable instead of repeating the diagnosis.\n"
        "Choose a follow_up_question that is relevant to the intent and different from recent conversation.\n"
        f"Tenant question: {question}\n"
        f"Context: {context_json}"
    )
    return system_prompt, user_prompt


def _try_ollama_chat(
    system_prompt: str, user_prompt: str, chat_history: List[Dict[str, str]] | None = None
) -> tuple[Dict[str, Any] | None, str | None]:
    if _ollama_is_temporarily_disabled():
        LOGGER.warning("ollama_chat_skipped reason=cooldown_active")
        return None, "Ollama temporarily disabled after recent failures"

    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    model = os.getenv("OLLAMA_MODEL", "llama3.1:8b")
    timeout_s = float(os.getenv("OLLAMA_CHAT_TIMEOUT_SECONDS", os.getenv("OLLAMA_TIMEOUT_SECONDS", "30")))

    started_at = time.perf_counter()
    raw, error_reason = _ollama_chat_completion(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        model=model,
        base_url=base_url,
        timeout_s=timeout_s,
        chat_history=chat_history,
    )
    elapsed_ms = (time.perf_counter() - started_at) * 1000.0
    if error_reason:
        _mark_ollama_failure()
        LOGGER.warning(
            "ollama_chat_failed model=%s timeout_s=%.1f elapsed_ms=%.1f reason=%s",
            model,
            timeout_s,
            elapsed_ms,
            error_reason,
        )
        return None, error_reason

    try:
        parsed = _parse_model_json(raw or "")
        answer = parsed.get("answer")
        suggestions = parsed.get("suggestions")
        follow_up_question = parsed.get("follow_up_question")
        if not isinstance(answer, str) or not answer.strip():
            _mark_ollama_failure()
            return None, "Ollama JSON missing answer"
        if not isinstance(suggestions, list):
            _mark_ollama_failure()
            return None, "Ollama JSON missing suggestions"
        clean_suggestions = _normalize_text_items(suggestions, 3)
        if not clean_suggestions:
            _mark_ollama_failure()
            return None, "Ollama suggestions were empty after normalization"
        if not isinstance(follow_up_question, str) or not follow_up_question.strip():
            follow_up_question = "Would you like me to turn these recommendations into an execution plan?"
        _mark_ollama_success()
        LOGGER.info(
            "ollama_chat_success model=%s elapsed_ms=%.1f answer_chars=%s suggestions=%s",
            model,
            elapsed_ms,
            len(answer.strip()),
            len(clean_suggestions[:3]),
        )
        return (
            {
                "provider": "ollama",
                "model": model,
                "answer": answer.strip(),
                "suggestions": clean_suggestions[:3],
                "follow_up_question": follow_up_question.strip(),
            },
            None,
        )
    except ValueError as exc:
        _mark_ollama_failure()
        return None, f"Ollama chat parse error: {exc}"
    except Exception as exc:
        _mark_ollama_failure()
        return None, f"Ollama chat unexpected error: {exc.__class__.__name__}"


def _heuristic_chat_answer(
    tenant_id: int,
    timeframe: str,
    category_id: str,
    question: str,
    top_data: Dict[str, Any],
    forecast_data: Dict[str, Any],
    period_growth: Dict[str, Any] | None = None,
    product_context: Dict[str, Any] | None = None,
    chat_history: List[Dict[str, str]] | None = None,
) -> Dict[str, Any]:
    categories = top_data.get("categories", [])
    top_category = categories[0] if categories else None
    top_product = top_category["top_products"][0] if top_category and top_category.get("top_products") else None

    fc_categories = forecast_data.get("categories", [])
    fc_top_category = fc_categories[0] if fc_categories else None
    fc_top_product = (
        fc_top_category["top_products"][0]
        if fc_top_category and fc_top_category.get("top_products")
        else None
    )

    scope = "all categories" if category_id == "ALL" else f"category {category_id}"
    question_l = question.lower()
    intent = _effective_intent(question, chat_history)
    period_growth = period_growth or {}
    product_context = product_context or {}
    focus_product = str(product_context.get("focus_product_id") or "").strip() or _pick_focus_product(
        question, top_data, forecast_data
    )
    current_metrics = product_context.get("current_metrics") or {}
    previous_metrics = product_context.get("previous_metrics") or {}
    growth_net_pct = product_context.get("growth_net_pct")
    growth_units_pct = product_context.get("growth_units_pct")
    category_rank = product_context.get("category_rank") or {}
    benchmarks = product_context.get("category_benchmarks") or {}

    if intent == "category_recovery_plan":
        answer, suggestions, follow_up = _category_recovery_plan_pack(
            category_id=category_id,
            top_data=top_data,
            period_growth=period_growth,
        )
        return {
            "provider": "heuristic",
            "model": "rule-based",
            "answer": answer,
            "suggestions": suggestions,
            "follow_up_question": _pick_non_repetitive_follow_up("category_recovery_plan", chat_history)
            or follow_up,
        }

    if intent == "pricing_plan":
        answer, suggestions, follow_up = _pricing_plan_pack(
            product_name=focus_product,
            current_metrics=current_metrics,
            benchmarks=benchmarks,
            growth_net_pct=growth_net_pct,
        )
        return {
            "provider": "heuristic",
            "model": "rule-based",
            "answer": answer,
            "suggestions": suggestions,
            "follow_up_question": _pick_non_repetitive_follow_up("pricing_plan", chat_history) or follow_up,
        }

    if intent == "campaign":
        answer, suggestions, follow_up = _campaign_pack(focus_product)
        return {
            "provider": "heuristic",
            "model": "rule-based",
            "answer": answer,
            "suggestions": suggestions,
            "follow_up_question": _pick_non_repetitive_follow_up("campaign", chat_history) or follow_up,
        }

    if intent == "pricing":
        curr_price = current_metrics.get("avg_net_price")
        curr_discount = current_metrics.get("discount_rate_pct")
        benchmark_discount = benchmarks.get("avg_discount_rate_pct")
        answer = (
            f"Here is a practical pricing plan for {focus_product}. "
            f"Current average net price is ${float(curr_price or 0):.2f}, "
            f"discount rate is {_format_pct(curr_discount)}, and period net-sales growth is {_format_pct(growth_net_pct)}."
        )
        suggestions = [
            (
                f"Run a 2-week A/B price test for {focus_product}: current price vs 5% lower price, "
                "and keep the option with better gross margin dollars."
            ),
            (
                f"Set a discount guardrail for {focus_product}: keep average discount between "
                f"{max(float(curr_discount or 0) - 2.0, 0):.1f}% and {float(curr_discount or 0) + 2.0:.1f}% "
                "to avoid margin leakage."
            ),
            (
                "Use bundle pricing instead of deeper standalone discounts to improve conversion "
                "while protecting per-unit margin."
            ),
        ]
        if benchmark_discount is not None:
            suggestions[1] = (
                f"Align discounting near category norms (current: {_format_pct(curr_discount)}, "
                f"category avg: {_format_pct(benchmark_discount)}) and test 1-2% adjustments weekly."
            )
        return {
            "provider": "heuristic",
            "model": "rule-based",
            "answer": answer,
            "suggestions": suggestions,
            "follow_up_question": _pick_non_repetitive_follow_up("pricing", chat_history),
        }

    if intent == "low_sales":
        answer = (
            f"{focus_product} appears to be underperforming in {scope}. "
            f"Current period net sales are ${float(current_metrics.get('net_sales_amt') or 0):,.2f} "
            f"({float(current_metrics.get('units_sold') or 0):,.0f} units), "
            f"with net-sales growth {_format_pct(growth_net_pct)} vs the previous period."
        )
        rank_txt = ""
        if category_rank.get("rank") and category_rank.get("total_products"):
            rank_txt = (
                f" It currently ranks #{category_rank['rank']} of {category_rank['total_products']} in its category."
            )
            answer += rank_txt
        suggestions = [
            f"Run a 7-day promotion for {focus_product} and measure daily conversion and unit lift.",
            f"Improve on-site visibility for {focus_product} by placing it in hero and best-seller slots.",
            (
                f"Test revised positioning copy for {focus_product} focusing on top customer benefits and social proof."
            ),
        ]
        return {
            "provider": "heuristic",
            "model": "rule-based",
            "answer": answer,
            "suggestions": suggestions,
            "follow_up_question": _pick_non_repetitive_follow_up("low_sales", chat_history),
        }

    if intent == "growth":
        answer = (
            f"To increase sales for {focus_product}, focus on three levers: "
            "a clear limited-time offer, stronger storefront placement, and a bundle to lift basket size."
        )
        suggestions = [
            f"Run a 7-day 10% promotion on {focus_product} and track conversion uplift daily.",
            f"Pin {focus_product} in hero placements and best-seller collections to increase product discovery.",
            f"Launch a bundle with {focus_product} plus a complementary item to improve average order value.",
        ]
        return {
            "provider": "heuristic",
            "model": "rule-based",
            "answer": answer,
            "suggestions": suggestions,
            "follow_up_question": _pick_non_repetitive_follow_up("growth", chat_history),
        }

    if intent == "category_performance":
        selected_category = (
            category_id if category_id != "ALL" else str((top_category or {}).get("category_id") or "selected category")
        )
        category_products = (top_category or {}).get("top_products", [])
        category_leader = category_products[0] if category_products else None
        category_laggard = category_products[-1] if len(category_products) > 1 else None
        category_growth_pct = period_growth.get("pct_change")
        current_net = float((period_growth.get("current_period") or {}).get("net_sales_amt") or 0.0)
        prev_net = float((period_growth.get("previous_period") or {}).get("net_sales_amt") or 0.0)

        if category_growth_pct is None:
            trend_text = (
                "I cannot compute a reliable period-over-period growth rate because the previous period baseline is near zero."
            )
        elif float(category_growth_pct) < 0:
            trend_text = f"Net sales are down {abs(float(category_growth_pct)):.2f}% versus the previous period."
        else:
            trend_text = f"Net sales are up {float(category_growth_pct):.2f}% versus the previous period."

        leader_text = ""
        if category_leader:
            leader_text = (
                f" The current leader is {category_leader['product_id']} at "
                f"${float(category_leader.get('net_sales_amt') or 0):,.2f} net sales."
            )
        laggard_text = ""
        if category_laggard:
            laggard_text = (
                f" Among the tracked products, {category_laggard['product_id']} is the weakest at "
                f"${float(category_laggard.get('net_sales_amt') or 0):,.2f}."
            )

        answer = (
            f"{selected_category} performance check: {trend_text} "
            f"Current period net sales are ${current_net:,.2f} versus ${prev_net:,.2f} in the previous period."
            f"{leader_text}{laggard_text}"
        )
        laggard_name = str((category_laggard or {}).get("product_id") or focus_product)
        leader_name = str((category_leader or {}).get("product_id") or focus_product)
        suggestions = [
            f"Run a 7-day targeted offer for {laggard_name} in {selected_category} and track daily conversion lift.",
            f"Shift 15-20% of paid spend toward {selected_category} products with highest margin, anchored by {leader_name}.",
            f"Bundle {laggard_name} with {leader_name} to improve attach rate and category revenue per order.",
        ]
        return {
            "provider": "heuristic",
            "model": "rule-based",
            "answer": answer,
            "suggestions": suggestions,
            "follow_up_question": _pick_non_repetitive_follow_up("category_performance", chat_history),
        }

    if intent == "forecast" or "forecast" in question_l:
        if fc_top_product:
            answer = (
                f"For tenant {tenant_id} in {scope}, the strongest forecasted product is "
                f"{fc_top_product['product_id']} with projected net sales "
                f"${fc_top_product['forecast_net_sales_amt']:,.2f} over the next horizon."
            )
        else:
            answer = (
                f"I do not have forecast data for tenant {tenant_id} in {scope} for the selected window."
            )
    elif "top product" in question_l or "best product" in question_l or "product" in question_l:
        if top_product:
            answer = (
                f"For tenant {tenant_id} in {scope}, the current top product is "
                f"{top_product['product_id']} with net sales ${top_product['net_sales_amt']:,.2f}."
            )
        else:
            answer = f"I do not have top-product results for tenant {tenant_id} in {scope}."
    else:
        answer = (
            f"For tenant {tenant_id}, I analyzed {scope} in the selected {timeframe} window. "
            f"Ask about top products, category performance, or forecast and I can provide targeted actions."
        )

    suggestion_product = (
        str((top_product or {}).get("product_id") or "").strip()
        or str((top_data.get("current_top_product") or {}).get("product_id") or "").strip()
        or focus_product
    )
    suggestions = [
        f"Run a time-boxed 10% promotion on {suggestion_product} to accelerate sell-through and test demand elasticity.",
        f"Place {suggestion_product} and other best-performing items in homepage and category hero slots to increase conversions.",
        f"Bundle {suggestion_product} with a complementary item at a small discount to lift average order value.",
    ]
    return {
        "provider": "heuristic",
        "model": "rule-based",
        "answer": answer,
        "suggestions": suggestions,
        "follow_up_question": _pick_non_repetitive_follow_up("general", chat_history),
    }


def _post_process_chat_result(
    result: Dict[str, Any],
    question: str,
    top_data: Dict[str, Any],
    forecast_data: Dict[str, Any],
    product_context: Dict[str, Any] | None = None,
    chat_history: List[Dict[str, str]] | None = None,
    category_id: str = "ALL",
    period_growth: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    intent = _effective_intent(question, chat_history)
    period_growth = period_growth or {}
    # Ensure campaign-style asks produce campaign-ready output even if model is generic.
    if intent == "category_recovery_plan":
        answer_text = str(result.get("answer", "")).lower()
        has_plan_markers = "week 1" in answer_text and "week 2" in answer_text
        if not has_plan_markers:
            answer, suggestions, follow_up = _category_recovery_plan_pack(
                category_id=category_id,
                top_data=top_data,
                period_growth=period_growth,
            )
            result["answer"] = answer
            result["suggestions"] = suggestions
            result["follow_up_question"] = follow_up
        else:
            result["suggestions"] = _normalize_text_items(result.get("suggestions", []), 3)
            if not result["suggestions"]:
                _, suggestions, _ = _category_recovery_plan_pack(
                    category_id=category_id,
                    top_data=top_data,
                    period_growth=period_growth,
                )
                result["suggestions"] = suggestions
        follow_up = str(result.get("follow_up_question", "")).strip().lower()
        if not follow_up or "inventory level" in follow_up:
            result["follow_up_question"] = _pick_non_repetitive_follow_up("category_recovery_plan", chat_history)
    elif intent == "pricing_plan":
        answer_text = str(result.get("answer", "")).lower()
        if "week 1" not in answer_text or "week 2" not in answer_text:
            focus_product = (
                str((product_context or {}).get("focus_product_id") or "").strip()
                or _pick_focus_product(question, top_data, forecast_data)
            )
            answer, suggestions, follow_up = _pricing_plan_pack(
                product_name=focus_product,
                current_metrics=(product_context or {}).get("current_metrics") or {},
                benchmarks=(product_context or {}).get("category_benchmarks") or {},
                growth_net_pct=(product_context or {}).get("growth_net_pct"),
            )
            result["answer"] = answer
            result["suggestions"] = suggestions
            result["follow_up_question"] = follow_up
        follow_up = str(result.get("follow_up_question", "")).strip().lower()
        if not follow_up or "inventory level" in follow_up:
            result["follow_up_question"] = _pick_non_repetitive_follow_up("pricing_plan", chat_history)
    elif intent == "campaign":
        answer_text = str(result.get("answer", ""))
        suggestions = _normalize_text_items(result.get("suggestions", []), 3)
        if (not suggestions) or ("draft" not in answer_text.lower() and "subject:" not in answer_text.lower()):
            focus_product = _pick_focus_product(question, top_data, forecast_data)
            answer, camp_suggestions, follow_up = _campaign_pack(focus_product)
            result["answer"] = answer
            result["suggestions"] = camp_suggestions
            result["follow_up_question"] = follow_up
        else:
            result["suggestions"] = suggestions
            follow_up = str(result.get("follow_up_question", "")).strip().lower()
            if not follow_up or "drafting campaign content" in follow_up:
                result["follow_up_question"] = _pick_non_repetitive_follow_up("campaign", chat_history)
    elif intent == "pricing":
        suggestions = _normalize_text_items(result.get("suggestions", []), 3)
        if not suggestions:
            focus_product = (
                str((product_context or {}).get("focus_product_id") or "").strip()
                or _pick_focus_product(question, top_data, forecast_data)
            )
            result["suggestions"] = [
                f"Run a 2-week A/B price test for {focus_product} with margin guardrails.",
                f"Test discount bands for {focus_product} in 1-2% increments each week.",
                f"Bundle {focus_product} with a complementary item to improve margin per order.",
            ]
        else:
            result["suggestions"] = suggestions
        follow_up = str(result.get("follow_up_question", "")).strip().lower()
        if not follow_up or "drafting campaign content" in follow_up:
            result["follow_up_question"] = _pick_non_repetitive_follow_up("pricing", chat_history)
    elif intent == "low_sales":
        suggestions = _normalize_text_items(result.get("suggestions", []), 3)
        if suggestions:
            result["suggestions"] = suggestions
        follow_up = str(result.get("follow_up_question", "")).strip().lower()
        if not follow_up or "drafting campaign content" in follow_up:
            result["follow_up_question"] = _pick_non_repetitive_follow_up("low_sales", chat_history)
    elif intent == "category_performance":
        answer_text = str(result.get("answer", "")).lower()
        top_category = (top_data.get("categories") or [None])[0] or {}
        top_products = top_category.get("top_products") or []
        leader = top_products[0] if top_products else None
        laggard = top_products[-1] if len(top_products) > 1 else None
        if "ask about top products" in answer_text or "i analyzed" in answer_text:
            category_name = str(top_category.get("category_id") or "selected category")
            leader_text = ""
            if leader:
                leader_text = (
                    f" {leader['product_id']} is currently leading with "
                    f"${float(leader.get('net_sales_amt') or 0):,.2f} net sales."
                )
            laggard_text = ""
            if laggard:
                laggard_text = (
                    f" {laggard['product_id']} is currently the weakest among tracked products at "
                    f"${float(laggard.get('net_sales_amt') or 0):,.2f}."
                )
            result["answer"] = (
                f"{category_name} is underperforming relative to your selected window.{leader_text}{laggard_text}"
            )

        suggestions = _normalize_text_items(result.get("suggestions", []), 3)
        if suggestions:
            result["suggestions"] = suggestions
        else:
            lead_name = str((leader or {}).get("product_id") or "your best product")
            lag_name = str((laggard or {}).get("product_id") or lead_name)
            result["suggestions"] = [
                f"Run a short promotion on {lag_name} to recover demand in this category.",
                f"Reallocate spend toward high-intent campaigns anchored by {lead_name}.",
                f"Bundle {lag_name} with {lead_name} to increase category conversion and basket size.",
            ]
        follow_up = str(result.get("follow_up_question", "")).strip().lower()
        if not follow_up or "drafting campaign content" in follow_up:
            result["follow_up_question"] = _pick_non_repetitive_follow_up("category_performance", chat_history)
    elif intent == "growth":
        answer_text = str(result.get("answer", "")).lower()
        if "ask about top products" in answer_text or "i analyzed" in answer_text:
            focus_product = _pick_focus_product(question, top_data, forecast_data)
            result["answer"] = (
                f"To improve sales for {focus_product}, prioritize a limited-time offer, "
                "high-visibility placement, and a bundle strategy."
            )
            result["suggestions"] = [
                f"Launch a 7-day offer for {focus_product} and monitor conversion daily.",
                f"Feature {focus_product} on homepage and category hero slots for this week.",
                f"Create a bundle around {focus_product} to increase average order value.",
            ]
            result["follow_up_question"] = (
                "Do you want me to draft campaign copy for email, SMS, and social using this strategy?"
            )
        else:
            result["suggestions"] = _normalize_text_items(result.get("suggestions", []), 3)
            if not result["suggestions"]:
                focus_product = _pick_focus_product(question, top_data, forecast_data)
                result["suggestions"] = [
                    f"Run a limited-time promotion on {focus_product} with daily performance checks.",
                    f"Increase visibility of {focus_product} in high-traffic storefront sections.",
                    f"Bundle {focus_product} with a complementary item to increase order value.",
                ]
            follow_up = str(result.get("follow_up_question", "")).strip().lower()
            if not follow_up or "drafting campaign content" in follow_up:
                result["follow_up_question"] = _pick_non_repetitive_follow_up("growth", chat_history)

    clean_suggestions = _normalize_text_items(result.get("suggestions", []), 3)
    if clean_suggestions:
        result["suggestions"] = clean_suggestions
    else:
        focus_product = (
            str((product_context or {}).get("focus_product_id") or "").strip()
            or _pick_focus_product(question, top_data, forecast_data)
        )
        result["suggestions"] = [
            f"Run a short promotion on {focus_product} and track daily conversion lift.",
            f"Improve visibility for {focus_product} in storefront hero placements.",
            f"Bundle {focus_product} with a complementary product to improve order value.",
        ]

    # Guardrail against obviously off-scope model artifacts.
    lowered_suggestions = [str(s).lower() for s in result.get("suggestions", [])]
    if any("stretch jeans" in s for s in lowered_suggestions):
        focus_product = (
            str((product_context or {}).get("focus_product_id") or "").strip()
            or _pick_focus_product(question, top_data, forecast_data)
        )
        result["suggestions"] = [
            f"Run a short promotion on {focus_product} and track daily conversion lift.",
            f"Increase visibility for {focus_product} in category and homepage hero placements.",
            f"Bundle {focus_product} with a complementary product to improve average order value.",
        ]

    follow_up_question = str(result.get("follow_up_question", "")).strip()
    if not follow_up_question:
        result["follow_up_question"] = _pick_non_repetitive_follow_up(intent, chat_history)
    else:
        prior_assistant_text = " ".join(
            str(item.get("content", "")).lower()
            for item in (chat_history or [])[-12:]
            if isinstance(item, dict) and str(item.get("role", "")).lower() == "assistant"
        )
        if follow_up_question.lower() in prior_assistant_text:
            result["follow_up_question"] = _pick_non_repetitive_follow_up(intent, chat_history)
    return result


def generate_explanation(
    tenant_id: int,
    timeframe: str,
    horizon_days: int,
    category_id: str,
    top_data: Dict[str, Any],
    forecast_data: Dict[str, Any],
    period_growth: Dict[str, Any],
) -> Dict[str, Any]:
    LOGGER.info(
        "explainability_start tenant_id=%s category_id=%s timeframe=%s horizon_days=%s",
        tenant_id,
        category_id,
        timeframe,
        horizon_days,
    )
    system_prompt, user_prompt = _build_prompt(
        tenant_id=tenant_id,
        timeframe=timeframe,
        horizon_days=horizon_days,
        category_id=category_id,
        top_data=top_data,
        forecast_data=forecast_data,
        period_growth=period_growth,
    )
    llm_result, failure_reason = _try_ollama(system_prompt, user_prompt)
    if llm_result:
        LOGGER.info(
            "explainability_provider tenant_id=%s category_id=%s provider=ollama",
            tenant_id,
            category_id,
        )
        return llm_result

    fallback = _heuristic_actions(
        tenant_id=tenant_id,
        timeframe=timeframe,
        category_id=category_id,
        top_data=top_data,
        forecast_data=forecast_data,
        period_growth=period_growth,
    )
    fallback["fallback_reason"] = failure_reason or "Unknown reason"
    fallback["ollama_base_url"] = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    fallback["ollama_model"] = os.getenv("OLLAMA_MODEL", "llama3.1:8b")
    LOGGER.warning(
        "explainability_provider tenant_id=%s category_id=%s provider=heuristic fallback_reason=%s",
        tenant_id,
        category_id,
        fallback["fallback_reason"],
    )
    return fallback


def generate_chat_answer(
    tenant_id: int,
    timeframe: str,
    horizon_days: int,
    category_id: str,
    question: str,
    top_data: Dict[str, Any],
    forecast_data: Dict[str, Any],
    period_growth: Dict[str, Any],
    chat_history: List[Dict[str, str]] | None = None,
    product_context: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    LOGGER.info(
        "copilot_start tenant_id=%s category_id=%s timeframe=%s horizon_days=%s",
        tenant_id,
        category_id,
        timeframe,
        horizon_days,
    )
    system_prompt, user_prompt = _build_chat_prompt(
        tenant_id=tenant_id,
        timeframe=timeframe,
        horizon_days=horizon_days,
        category_id=category_id,
        question=question,
        top_data=top_data,
        forecast_data=forecast_data,
        period_growth=period_growth,
        chat_history=chat_history,
        product_context=product_context,
    )
    llm_result, failure_reason = _try_ollama_chat(system_prompt, user_prompt, chat_history=chat_history)
    if llm_result:
        LOGGER.info(
            "copilot_provider tenant_id=%s category_id=%s provider=ollama",
            tenant_id,
            category_id,
        )
        return _post_process_chat_result(
            llm_result,
            question,
            top_data,
            forecast_data,
            product_context=product_context,
            chat_history=chat_history,
            category_id=category_id,
            period_growth=period_growth,
        )

    fallback = _heuristic_chat_answer(
        tenant_id=tenant_id,
        timeframe=timeframe,
        category_id=category_id,
        question=question,
        top_data=top_data,
        forecast_data=forecast_data,
        period_growth=period_growth,
        product_context=product_context,
        chat_history=chat_history,
    )
    fallback["fallback_reason"] = failure_reason or "Unknown reason"
    fallback["ollama_base_url"] = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    fallback["ollama_model"] = os.getenv("OLLAMA_MODEL", "llama3.1:8b")
    LOGGER.warning(
        "copilot_provider tenant_id=%s category_id=%s provider=heuristic fallback_reason=%s",
        tenant_id,
        category_id,
        fallback["fallback_reason"],
    )
    return _post_process_chat_result(
        fallback,
        question,
        top_data,
        forecast_data,
        product_context=product_context,
        chat_history=chat_history,
        category_id=category_id,
        period_growth=period_growth,
    )
