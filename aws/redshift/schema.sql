-- =====================================================================
-- Optional: Amazon Redshift version of the star schema.
--
-- Differences from the PostgreSQL DDL (sql/warehouse/01_schema.sql):
--  * No declarative partitions or secondary indexes in Redshift. Physical
--    design is expressed with distribution and sort keys instead.
--  * fact_sales is DISTKEY(product_key): the largest join (fact x
--    dim_product) is then co-located. Small dimensions use DISTSTYLE ALL
--    (a full copy on every node), so their joins never move data.
--  * SORTKEY(date_key) lets Redshift skip blocks for date-range filters
--    (zone maps) - the same role partition pruning plays in PostgreSQL.
--  * PK/FK constraints are informational only in Redshift (not enforced),
--    which is why the pipeline validates keys before loading.
-- =====================================================================

CREATE SCHEMA IF NOT EXISTS dw;

CREATE TABLE IF NOT EXISTS dw.dim_date (
    date_key INTEGER NOT NULL PRIMARY KEY, week_id SMALLINT NOT NULL,
    week_start_date DATE NOT NULL, week_end_date DATE NOT NULL,
    year SMALLINT NOT NULL, quarter SMALLINT NOT NULL, month SMALLINT NOT NULL,
    month_name VARCHAR(12) NOT NULL, iso_week SMALLINT NOT NULL,
    is_holiday_week BOOLEAN NOT NULL, holiday_name VARCHAR(64)
) DISTSTYLE ALL SORTKEY (date_key);

CREATE TABLE IF NOT EXISTS dw.dim_product (
    product_key BIGINT NOT NULL PRIMARY KEY, upc BIGINT NOT NULL, com_code INTEGER,
    descrip VARCHAR(64), descrip_clean VARCHAR(64), size_raw VARCHAR(16),
    size_oz DECIMAL(8,2), size_kind VARCHAR(16), case_pack INTEGER, nitem BIGINT,
    manufacturer_code BIGINT, brand VARCHAR(32) NOT NULL, brand_source VARCHAR(32) NOT NULL,
    brand_confidence VARCHAR(8) NOT NULL, is_discontinued BOOLEAN, is_trial_size BOOLEAN,
    is_combo_store_only BOOLEAN
) DISTSTYLE ALL;

CREATE TABLE IF NOT EXISTS dw.dim_store (
    store_key INTEGER NOT NULL PRIMARY KEY, first_week_id SMALLINT, last_week_id SMALLINT,
    first_active_date DATE, last_active_date DATE, weeks_active INTEGER,
    products_carried INTEGER, store_name VARCHAR(32) NOT NULL
) DISTSTYLE ALL;

CREATE TABLE IF NOT EXISTS dw.dim_promotion (
    promo_key SMALLINT NOT NULL PRIMARY KEY, promo_type VARCHAR(32) NOT NULL,
    sale_codes VARCHAR(16) NOT NULL, description VARCHAR(256) NOT NULL, is_promo BOOLEAN NOT NULL
) DISTSTYLE ALL;

CREATE TABLE IF NOT EXISTS dw.fact_sales (
    date_key INTEGER NOT NULL REFERENCES dw.dim_date (date_key),
    store_key INTEGER NOT NULL REFERENCES dw.dim_store (store_key),
    product_key BIGINT NOT NULL REFERENCES dw.dim_product (product_key),
    promo_key SMALLINT NOT NULL REFERENCES dw.dim_promotion (promo_key),
    week_id SMALLINT NOT NULL, units_sold INTEGER NOT NULL, bundle_qty SMALLINT NOT NULL,
    bundle_price DECIMAL(10,2) NOT NULL, unit_price DECIMAL(12,4) NOT NULL,
    unit_cost DECIMAL(12,4) NOT NULL, gross_margin_pct DECIMAL(6,2) NOT NULL,
    revenue DECIMAL(14,4) NOT NULL, cost_of_goods DECIMAL(14,4) NOT NULL,
    gross_profit DECIMAL(14,4) NOT NULL, is_promo BOOLEAN NOT NULL,
    PRIMARY KEY (date_key, store_key, product_key)
) DISTKEY (product_key) SORTKEY (date_key);

-- Load from the Gold Parquet files on S3 (replace bucket and role).
-- Parquet COPY maps columns by position, so the Gold column order must match.
-- COPY dw.dim_date      FROM 's3://<bucket>/lake/gold/dim_date/'      IAM_ROLE '<redshift-role-arn>' FORMAT AS PARQUET;
-- COPY dw.dim_product   FROM 's3://<bucket>/lake/gold/dim_product/'   IAM_ROLE '<redshift-role-arn>' FORMAT AS PARQUET;
-- COPY dw.dim_store     FROM 's3://<bucket>/lake/gold/dim_store/'     IAM_ROLE '<redshift-role-arn>' FORMAT AS PARQUET;
-- COPY dw.dim_promotion FROM 's3://<bucket>/lake/gold/dim_promotion/' IAM_ROLE '<redshift-role-arn>' FORMAT AS PARQUET;
-- The fact's partition column (year) lives in the folder name, not in the
-- files; query it through Redshift Spectrum (Glue catalog table gold_fact_sales)
-- or COPY each year folder:
-- COPY dw.fact_sales FROM 's3://<bucket>/lake/gold/fact_sales/year=1994/' IAM_ROLE '<redshift-role-arn>' FORMAT AS PARQUET;
