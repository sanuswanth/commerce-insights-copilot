from __future__ import annotations

import os
import tempfile
import unittest

from app.analytics import get_categories, get_period_growth, get_tenants, get_top_products
from app.db import get_connection, init_db
from app.forecast import generate_forecast
from app.llm import generate_explanation
from app.seed import seed_if_empty


class CommerceInsightsSmokeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        os.environ["COMMERCE_DEMO_DB_PATH"] = f"{self.temp_dir.name}/sales_demo_test.db"
        init_db()
        conn = get_connection()
        try:
            seed_if_empty(conn)
        finally:
            conn.close()

    def tearDown(self) -> None:
        os.environ.pop("COMMERCE_DEMO_DB_PATH", None)

    def test_seeded_analytics_and_forecast(self) -> None:
        conn = get_connection()
        try:
            tenants = get_tenants(conn)
            self.assertGreaterEqual(len(tenants), 1)
            tenant_id = tenants[0]["tenant_id"]

            categories = get_categories(conn, tenant_id)
            self.assertIn("Beauty", categories)

            top_products = get_top_products(
                conn,
                tenant_id=tenant_id,
                timeframe="month",
                category_id="ALL",
                top_n=3,
            )
            self.assertEqual(top_products["tenant_id"], tenant_id)
            self.assertIsNotNone(top_products["current_top_product"])
            self.assertGreater(len(top_products["category_breakdown"]), 0)

            forecast = generate_forecast(
                conn,
                tenant_id=tenant_id,
                horizon_days=30,
                top_n=3,
                category_id="ALL",
            )
            self.assertEqual(forecast["tenant_id"], tenant_id)
            self.assertEqual(forecast["horizon_days"], 30)
            self.assertGreater(len(forecast["categories"]), 0)

            growth = get_period_growth(
                conn,
                tenant_id=tenant_id,
                timeframe="month",
                category_id="ALL",
            )
            explanation = generate_explanation(
                tenant_id=tenant_id,
                timeframe="month",
                horizon_days=30,
                category_id="ALL",
                top_data=top_products,
                forecast_data=forecast,
                period_growth=growth,
            )
            self.assertIn("summary", explanation)
            self.assertIn("actions", explanation)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
