-- =====================================================================
-- Secondary indexes. Created on the partitioned parent, so PostgreSQL
-- creates the matching index on every partition automatically.
--
-- Why these:
--  * PK (date_key, store_key, product_key) already serves date-range scans.
--  * Product drill-downs ("weekly sales of UPC X") filter on product_key
--    first -> (product_key, date_key).
--  * Store scorecards filter on store_key first -> (store_key, date_key).
--  * Only ~7% of rows are promoted; a partial index keeps promo analysis
--    fast without indexing the 93% of non-promo rows.
-- Measured effect: see docs/benchmarks.md (EXPLAIN ANALYZE before/after).
-- =====================================================================
CREATE INDEX IF NOT EXISTS ix_fact_sales_product_date ON dw.fact_sales (product_key, date_key);
CREATE INDEX IF NOT EXISTS ix_fact_sales_store_date   ON dw.fact_sales (store_key, date_key);
CREATE INDEX IF NOT EXISTS ix_fact_sales_promo        ON dw.fact_sales (promo_key, date_key) WHERE promo_key <> 0;

CREATE INDEX IF NOT EXISTS ix_dim_product_brand ON dw.dim_product (brand);
CREATE INDEX IF NOT EXISTS ix_dim_date_year_month ON dw.dim_date (year, month);
