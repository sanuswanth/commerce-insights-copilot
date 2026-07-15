# Commerce Insights Copilot

Local small-business sales analytics demo with synthetic commerce data, category/product forecasting, and an AI-style insights copilot.

This project is a portfolio-friendly prototype for the kind of workflow a merchant might expect in accounting or commerce tools: "What sold best?", "What should I focus on next month?", and "Why are sales down in this category?" It runs locally with no required third-party dependencies.

## Portfolio Snapshot

- **Domain:** small-business sales intelligence, product/category analytics, and forecasting.
- **Core stack:** Python standard library HTTP server, SQLite, vanilla HTML/CSS/JavaScript.
- **Data:** deterministic synthetic multi-tenant commerce data generated locally.
- **AI layer:** optional local Ollama integration with deterministic heuristic fallbacks.
- **Best read for:** API design, analytics queries, forecasting logic, explainability, and lightweight full-stack implementation.

## Features

- Tenant/category filters with week, month, year, and custom date windows.
- Top product and category breakdowns by net sales, units, margin, refunds, and discounts.
- Forecast model using recent trend plus weekday seasonality.
- Interactive insights panel with actions and fallback reasoning when no local LLM is available.
- Chat-style sales copilot for questions about revenue, pricing, low sales, campaigns, and forecasts.
- Cache warm-up helper for demos and walkthroughs.

## Run Locally

```bash
python3 -m app.main
```

Open:

- UI: `http://127.0.0.1:8000/`
- Health: `http://127.0.0.1:8000/api/health`
- Tenants: `http://127.0.0.1:8000/api/tenants`
- Categories: `http://127.0.0.1:8000/api/categories?tenant_id=1001`
- Top products: `http://127.0.0.1:8000/api/top-products?tenant_id=1001&timeframe=month&category_id=ALL`
- Forecast: `http://127.0.0.1:8000/api/forecast?tenant_id=1001&horizon_days=30&category_id=ALL`

On first boot, the app creates and seeds `sales_demo.db`. That file is generated runtime data and is intentionally ignored by Git.

## Optional Local LLM

The core demo works without Ollama. If Ollama is unavailable, the API returns heuristic summaries and actions.

Optional setup:

```bash
ollama pull llama3.1:8b
export OLLAMA_BASE_URL=http://localhost:11434
export OLLAMA_MODEL=llama3.1:8b
```

Useful environment variables:

```bash
export COMMERCE_DEMO_LOG_LEVEL=INFO
export COMMERCE_DEMO_LOG_FILE=/tmp/commerce_demo_server.log
export COMMERCE_DEMO_DB_PATH=/tmp/commerce_insights_demo.db
export OLLAMA_INSIGHTS_TIMEOUT_SECONDS=25
export OLLAMA_CHAT_TIMEOUT_SECONDS=30
export OLLAMA_COOLDOWN_SECONDS=20
export OLLAMA_KEEP_ALIVE=10m
```

Chat API example:

```bash
curl -s -X POST http://127.0.0.1:8000/api/llm-chat \
  -H 'Content-Type: application/json' \
  -d '{
    "tenant_id": 1001,
    "category_id": "Beauty",
    "timeframe": "month",
    "horizon_days": 30,
    "question": "What product should I focus on next month?"
  }'
```

## Cache Warm-Up

Use the warm script before a live walkthrough:

```bash
./warm_demo.sh --mode quick
```

Longer warm-up:

```bash
./warm_demo.sh --mode full --max-categories 4
```

Keep cache hot:

```bash
./warm_demo.sh --mode quick --keep-warm --interval-seconds 25
```

## Tests

```bash
python3 -m unittest discover -s tests
```

The smoke tests use an isolated temporary SQLite database through `COMMERCE_DEMO_DB_PATH`.

## Project Layout

```text
app/
  analytics.py        # top-products, category metrics, growth windows
  db.py               # SQLite connection and schema initialization
  forecast.py         # trend + weekday seasonality forecast
  llm.py              # Ollama integration and deterministic fallbacks
  main.py             # stdlib HTTP server and JSON routes
  seed.py             # deterministic synthetic commerce data
  static/             # vanilla dashboard UI
sql/
  schema.sql
tests/
  test_smoke.py
warm_demo.sh
```

## Notes

This is a local demo using synthetic data. It is not affiliated with any accounting, commerce, or payment platform.
