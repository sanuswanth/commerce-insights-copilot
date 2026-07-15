from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import os
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from typing import Any, Dict
from urllib.parse import parse_qs, urlparse

from app.analytics import (
    get_categories,
    get_copilot_product_context,
    get_period_growth,
    get_tenants,
    get_top_products,
)
from app.db import get_connection, init_db
from app.forecast import MODEL_VERSION, generate_forecast
from app.llm import generate_chat_answer, generate_explanation
from app.seed import seed_if_empty


STATIC_DIR = Path(__file__).parent / "static"
CACHE_TTL_SECONDS = 45
_CACHE_LOCK = Lock()
_RESPONSE_CACHE: Dict[str, tuple[float, Any]] = {}
LOGGER = logging.getLogger("commerce_demo")


def _resolve_log_level(raw_level: str) -> int:
    level_name = (raw_level or "INFO").strip().upper()
    return getattr(logging, level_name, logging.INFO)


def configure_logging() -> None:
    if LOGGER.handlers:
        return
    log_level = _resolve_log_level(os.getenv("COMMERCE_DEMO_LOG_LEVEL", "INFO"))
    log_file = os.getenv("COMMERCE_DEMO_LOG_FILE", "").strip()
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"
    )
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    LOGGER.setLevel(log_level)
    LOGGER.addHandler(stream_handler)
    if log_file:
        file_handler = logging.FileHandler(log_file)
        file_handler.setFormatter(formatter)
        LOGGER.addHandler(file_handler)
    LOGGER.propagate = False
    LOGGER.info(
        "logging_configured level=%s file=%s",
        logging.getLevelName(log_level),
        log_file or "disabled",
    )


def _cache_key(*parts: Any) -> str:
    return json.dumps(parts, sort_keys=True, default=str)


def _cache_get(key: str) -> Any | None:
    now = time.time()
    with _CACHE_LOCK:
        entry = _RESPONSE_CACHE.get(key)
        if not entry:
            return None
        ts, value = entry
        if now - ts > CACHE_TTL_SECONDS:
            _RESPONSE_CACHE.pop(key, None)
            return None
        return value


def _cache_set(key: str, value: Any) -> None:
    with _CACHE_LOCK:
        _RESPONSE_CACHE[key] = (time.time(), value)


def initialize_data() -> None:
    init_db()
    conn = get_connection()
    try:
        seed_if_empty(conn)
    finally:
        conn.close()


class DemoRequestHandler(BaseHTTPRequestHandler):
    server_version = "CommerceInsightsServer/1.0"

    def _begin_request(self) -> None:
        self._request_id = uuid.uuid4().hex[:12]
        self._started_at = time.perf_counter()
        self._response_status: int | None = None

    def _request_id_value(self) -> str:
        return str(getattr(self, "_request_id", "-"))

    def _log_request_done(self, path: str) -> None:
        started = getattr(self, "_started_at", None)
        duration_ms = 0.0
        if isinstance(started, float):
            duration_ms = (time.perf_counter() - started) * 1000.0
        status = getattr(self, "_response_status", None) or 0
        LOGGER.info(
            "request_id=%s method=%s path=%s status=%s duration_ms=%.1f client=%s",
            self._request_id_value(),
            self.command,
            path,
            status,
            duration_ms,
            self.client_address[0] if self.client_address else "-",
        )

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._response_status = status
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("X-Request-ID", self._request_id_value())
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # Browser/client closed connection before response finished.
            LOGGER.warning(
                "request_id=%s disconnected_while_sending_json status=%s",
                self._request_id_value(),
                status,
            )
            return

    def _send_file(self, file_path: Path) -> None:
        if not file_path.exists() or not file_path.is_file():
            self._send_json({"detail": "Not Found"}, status=HTTPStatus.NOT_FOUND)
            return
        content = file_path.read_bytes()
        content_type, _ = mimetypes.guess_type(str(file_path))
        self._response_status = 200
        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type or "application/octet-stream")
            self.send_header("X-Request-ID", self._request_id_value())
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            # Browser/client closed connection before response finished.
            LOGGER.warning(
                "request_id=%s disconnected_while_sending_file path=%s",
                self._request_id_value(),
                file_path.name,
            )
            return

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            raise ValueError("Invalid JSON body")

    @staticmethod
    def _parse_int(params: Dict[str, list[str]], key: str, required: bool = False, default: int = 0) -> int:
        values = params.get(key)
        if not values or values[0] == "":
            if required:
                raise ValueError(f"Missing query parameter: {key}")
            return default
        try:
            return int(values[0])
        except ValueError:
            raise ValueError(f"Query parameter '{key}' must be an integer")

    @staticmethod
    def _parse_str(params: Dict[str, list[str]], key: str, default: str | None = None) -> str | None:
        values = params.get(key)
        if not values:
            return default
        value = values[0].strip()
        return value if value else default

    @staticmethod
    def _parse_bool(
        params: Dict[str, list[str]], key: str, required: bool = False, default: bool = False
    ) -> bool:
        values = params.get(key)
        if not values or values[0] == "":
            if required:
                raise ValueError(f"Missing query parameter: {key}")
            return default
        value = values[0].strip().lower()
        if value in {"1", "true", "yes", "y", "on"}:
            return True
        if value in {"0", "false", "no", "n", "off"}:
            return False
        raise ValueError(f"Query parameter '{key}' must be a boolean")

    @staticmethod
    def _coerce_bool(value: Any, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            v = value.strip().lower()
            if v in {"1", "true", "yes", "y", "on"}:
                return True
            if v in {"0", "false", "no", "n", "off"}:
                return False
            return default
        return bool(value)

    def _handle_get_api(self, path: str, params: Dict[str, list[str]]) -> None:
        conn = get_connection()
        try:
            if path == "/api/health":
                self._send_json({"status": "ok"})
                return

            if path == "/api/tenants":
                self._send_json({"tenants": get_tenants(conn)})
                return

            if path == "/api/categories":
                tenant_id = self._parse_int(params, "tenant_id", required=True)
                if tenant_id < 1:
                    raise ValueError("tenant_id must be >= 1")
                key = _cache_key("categories", tenant_id)
                payload = _cache_get(key)
                if payload is None:
                    payload = {
                        "tenant_id": tenant_id,
                        "categories": get_categories(conn, tenant_id),
                    }
                    _cache_set(key, payload)
                self._send_json(payload)
                return

            if path == "/api/forecast-model":
                self._send_json(
                    {
                        "model_version": MODEL_VERSION,
                        "model_type": "trend + weekday seasonality",
                        "description": (
                            "Per-product daily linear trend with day-of-week seasonality and "
                            "confidence estimated from historical variance."
                        ),
                    }
                )
                return

            if path == "/api/top-products":
                tenant_id = self._parse_int(params, "tenant_id", required=True)
                timeframe = self._parse_str(params, "timeframe", "month") or "month"
                as_of = self._parse_str(params, "as_of")
                top_n = self._parse_int(params, "top_n", default=5)
                category_id = self._parse_str(params, "category_id", "ALL")
                start_date = self._parse_str(params, "start_date")
                end_date = self._parse_str(params, "end_date")
                if tenant_id < 1:
                    raise ValueError("tenant_id must be >= 1")
                if top_n < 1 or top_n > 20:
                    raise ValueError("top_n must be between 1 and 20")
                key = _cache_key(
                    "top-products",
                    tenant_id,
                    timeframe,
                    as_of,
                    top_n,
                    category_id,
                    start_date,
                    end_date,
                )
                payload = _cache_get(key)
                if payload is None:
                    payload = get_top_products(
                        conn=conn,
                        tenant_id=tenant_id,
                        timeframe=timeframe,
                        as_of=as_of,
                        top_n=top_n,
                        category_id=category_id,
                        start_date=start_date,
                        end_date=end_date,
                    )
                    _cache_set(key, payload)
                self._send_json(payload)
                return

            if path == "/api/forecast":
                tenant_id = self._parse_int(params, "tenant_id", required=True)
                horizon_days = self._parse_int(params, "horizon_days", default=30)
                training_days = self._parse_int(params, "training_days", default=120)
                top_n = self._parse_int(params, "top_n", default=5)
                as_of = self._parse_str(params, "as_of")
                category_id = self._parse_str(params, "category_id", "ALL")
                if tenant_id < 1:
                    raise ValueError("tenant_id must be >= 1")
                key = _cache_key(
                    "forecast",
                    tenant_id,
                    horizon_days,
                    training_days,
                    as_of,
                    top_n,
                    category_id,
                )
                payload = _cache_get(key)
                if payload is None:
                    payload = generate_forecast(
                        conn=conn,
                        tenant_id=tenant_id,
                        horizon_days=horizon_days,
                        training_days=training_days,
                        as_of=as_of,
                        top_n=top_n,
                        category_id=category_id,
                    )
                    _cache_set(key, payload)
                self._send_json(payload)
                return

            self._send_json({"detail": "Not Found"}, status=HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            LOGGER.warning(
                "request_id=%s bad_get_request path=%s detail=%s",
                self._request_id_value(),
                path,
                str(exc),
            )
            self._send_json({"detail": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        finally:
            conn.close()

    def do_GET(self) -> None:  # noqa: N802
        self._begin_request()
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        try:
            if path.startswith("/api/"):
                self._handle_get_api(path, params)
                return

            if path == "/":
                self._send_file(STATIC_DIR / "index.html")
                return

            if path.startswith("/static/"):
                rel = path[len("/static/") :]
                if ".." in rel:
                    self._send_json({"detail": "Invalid path"}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_file(STATIC_DIR / rel)
                return

            self._send_json({"detail": "Not Found"}, status=HTTPStatus.NOT_FOUND)
        finally:
            self._log_request_done(path)

    def do_POST(self) -> None:  # noqa: N802
        self._begin_request()
        parsed = urlparse(self.path)
        path = parsed.path

        if path not in {"/api/explainability", "/api/llm-chat"}:
            self._send_json({"detail": "Not Found"}, status=HTTPStatus.NOT_FOUND)
            self._log_request_done(path)
            return

        try:
            body = self._read_json_body()
            tenant_id = int(body.get("tenant_id"))
            category_id = str(body.get("category_id", "ALL"))
            timeframe = str(body.get("timeframe", "month"))
            horizon_days = int(body.get("horizon_days", 30))
            as_of = body.get("as_of")
            start_date = body.get("start_date")
            end_date = body.get("end_date")
            include_forecast = self._coerce_bool(body.get("include_forecast"), default=True)
            if timeframe not in {"week", "month", "year", "custom"}:
                raise ValueError("timeframe must be one of: week, month, year, custom")
            if horizon_days < 1 or horizon_days > 180:
                raise ValueError("horizon_days must be between 1 and 180")
            if tenant_id < 1:
                raise ValueError("tenant_id must be >= 1")

            chat_history: list[dict[str, str]] = []
            raw_history = body.get("chat_history", [])
            if isinstance(raw_history, list):
                for item in raw_history[-12:]:
                    if not isinstance(item, dict):
                        continue
                    role = str(item.get("role", "")).strip().lower()
                    content = str(item.get("content", "")).strip()
                    if role not in {"user", "assistant"} or not content:
                        continue
                    chat_history.append({"role": role, "content": content[:1200]})

            if path == "/api/llm-chat":
                question = str(body.get("question", "")).strip()
                if not question:
                    raise ValueError("question is required for /api/llm-chat")
        except (TypeError, ValueError) as exc:
            LOGGER.warning(
                "request_id=%s bad_post_request path=%s detail=%s",
                self._request_id_value(),
                path,
                str(exc),
            )
            self._send_json({"detail": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            self._log_request_done(path)
            return

        conn = get_connection()
        try:
            if not as_of and timeframe == "custom" and end_date:
                as_of = end_date

            use_post_cache = path == "/api/explainability"
            post_cache_key = _cache_key(
                path,
                tenant_id,
                category_id,
                timeframe,
                horizon_days,
                as_of,
                start_date,
                end_date,
                include_forecast,
                question if path == "/api/llm-chat" else None,
            )
            if use_post_cache:
                cached_post_payload = _cache_get(post_cache_key)
                if cached_post_payload is not None:
                    self._send_json(cached_post_payload)
                    return

            top_key = _cache_key(
                "top-products",
                tenant_id,
                timeframe,
                as_of,
                8,
                category_id,
                start_date,
                end_date,
            )
            top = _cache_get(top_key)
            if top is None:
                top = get_top_products(
                    conn=conn,
                    tenant_id=tenant_id,
                    timeframe=timeframe,
                    as_of=as_of,
                    top_n=8,
                    category_id=category_id,
                    start_date=start_date,
                    end_date=end_date,
                )
                _cache_set(top_key, top)

            if include_forecast:
                forecast_key = _cache_key(
                    "forecast",
                    tenant_id,
                    horizon_days,
                    120,
                    as_of,
                    8,
                    category_id,
                )
                forecast_result = _cache_get(forecast_key)
                if forecast_result is None:
                    forecast_result = generate_forecast(
                        conn=conn,
                        tenant_id=tenant_id,
                        horizon_days=horizon_days,
                        as_of=as_of,
                        training_days=120,
                        top_n=8,
                        category_id=category_id,
                    )
                    _cache_set(forecast_key, forecast_result)
            else:
                forecast_result = {
                    "tenant_id": tenant_id,
                    "selected_category": category_id,
                    "as_of": as_of,
                    "horizon_days": horizon_days,
                    "training_days": 0,
                    "model_version": MODEL_VERSION,
                    "categories": [],
                }

            growth_key = _cache_key(
                "growth",
                tenant_id,
                timeframe,
                as_of,
                category_id,
                start_date,
                end_date,
            )
            growth = _cache_get(growth_key)
            if growth is None:
                growth = get_period_growth(
                    conn=conn,
                    tenant_id=tenant_id,
                    timeframe=timeframe,
                    as_of=as_of,
                    category_id=category_id,
                    start_date=start_date,
                    end_date=end_date,
                )
                _cache_set(growth_key, growth)

            if path == "/api/explainability":
                explanation = generate_explanation(
                    tenant_id=tenant_id,
                    timeframe=timeframe,
                    horizon_days=horizon_days,
                    category_id=category_id,
                    top_data=top,
                    forecast_data=forecast_result,
                    period_growth=growth,
                )
                payload = {
                    "tenant_id": tenant_id,
                    "category_id": category_id,
                    "timeframe": timeframe,
                    "horizon_days": horizon_days,
                    "explanation": explanation,
                }
                if use_post_cache:
                    _cache_set(post_cache_key, payload)
                self._send_json(payload)
                return

            chat_answer = generate_chat_answer(
                tenant_id=tenant_id,
                timeframe=timeframe,
                horizon_days=horizon_days,
                category_id=category_id,
                question=question,
                top_data=top,
                forecast_data=forecast_result,
                period_growth=growth,
                chat_history=chat_history,
                product_context=get_copilot_product_context(
                    conn=conn,
                    tenant_id=tenant_id,
                    timeframe=timeframe,
                    category_id=category_id,
                    question=question,
                    top_data=top,
                    chat_history=chat_history,
                    start_date=start_date,
                    end_date=end_date,
                    as_of=as_of,
                ),
            )
            payload = {
                "tenant_id": tenant_id,
                "category_id": category_id,
                "timeframe": timeframe,
                "horizon_days": horizon_days,
                "question": question,
                "response": chat_answer,
            }
            self._send_json(payload)
        except ValueError as exc:
            LOGGER.warning(
                "request_id=%s post_validation_error path=%s detail=%s",
                self._request_id_value(),
                path,
                str(exc),
            )
            self._send_json({"detail": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception(
                "request_id=%s post_internal_error path=%s error=%s",
                self._request_id_value(),
                path,
                exc.__class__.__name__,
            )
            self._send_json(
                {"detail": f"Internal server error: {exc.__class__.__name__}"},
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )
        finally:
            conn.close()
            self._log_request_done(path)

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep console output compact.
        return


def run(host: str = "127.0.0.1", port: int = 8000) -> None:
    configure_logging()
    initialize_data()
    server = ThreadingHTTPServer((host, port), DemoRequestHandler)
    LOGGER.info("server_start host=%s port=%s pid=%s", host, port, os.getpid())
    print(f"Commerce Insights Copilot running on http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Commerce Insights Copilot server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8000, type=int)
    args = parser.parse_args()
    run(host=args.host, port=args.port)
