-- SQLite-compatible DDL for the demo aggregate tables.
-- Note: Redshift-only clauses (DISTSTYLE, DISTKEY, SORTKEY) are omitted.

CREATE TABLE IF NOT EXISTS gold_category_sales_agg (
  tenant_id            INTEGER       NOT NULL,
  dt                   TEXT          NOT NULL, -- day bucket YYYY-MM-DD

  category_id          TEXT          NOT NULL,
  channel_id           TEXT          NOT NULL DEFAULT 'ALL',
  location_id          TEXT          NOT NULL DEFAULT 'ALL',
  currency             TEXT          NOT NULL,

  gross_sales_amt      NUMERIC       NOT NULL,
  net_sales_amt        NUMERIC       NOT NULL,
  units_sold           INTEGER       NOT NULL,
  refund_amt           NUMERIC       NOT NULL,
  discount_amt         NUMERIC       NOT NULL,

  cogs_amt             NUMERIC,
  gross_margin_amt     NUMERIC,

  as_of_ts             TEXT          NOT NULL,
  model_version        TEXT,
  is_forecast          INTEGER       NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS gold_category_product_sales_agg (
  tenant_id            INTEGER       NOT NULL,
  dt                   TEXT          NOT NULL,

  category_id          TEXT          NOT NULL,
  product_id           TEXT          NOT NULL,
  channel_id           TEXT          NOT NULL DEFAULT 'ALL',
  location_id          TEXT          NOT NULL DEFAULT 'ALL',
  currency             TEXT          NOT NULL,

  gross_sales_amt      NUMERIC       NOT NULL,
  net_sales_amt        NUMERIC       NOT NULL,
  units_sold           INTEGER       NOT NULL,
  refund_amt           NUMERIC       NOT NULL,
  discount_amt         NUMERIC       NOT NULL,

  cogs_amt             NUMERIC,
  gross_margin_amt     NUMERIC,

  as_of_ts             TEXT          NOT NULL,
  model_version        TEXT,
  is_forecast          INTEGER       NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_cat_sales_tenant_dt_category
ON gold_category_sales_agg (tenant_id, dt, category_id);

CREATE INDEX IF NOT EXISTS idx_cat_prod_sales_tenant_dt_category_product
ON gold_category_product_sales_agg (tenant_id, dt, category_id, product_id);

CREATE INDEX IF NOT EXISTS idx_cat_prod_sales_tenant_category_dt_forecast
ON gold_category_product_sales_agg (tenant_id, category_id, dt, is_forecast);

CREATE INDEX IF NOT EXISTS idx_cat_prod_sales_tenant_product_dt_forecast
ON gold_category_product_sales_agg (tenant_id, product_id, dt, is_forecast);

CREATE INDEX IF NOT EXISTS idx_cat_sales_tenant_category_dt_forecast
ON gold_category_sales_agg (tenant_id, category_id, dt, is_forecast);
