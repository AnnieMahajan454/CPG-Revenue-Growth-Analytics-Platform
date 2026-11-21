-- =====================================================================
-- CPG Data Engineering & Analytics Platform - PostgreSQL warehouse DDL
-- Idempotent: safe to run on every pipeline start.
-- =====================================================================

CREATE SCHEMA IF NOT EXISTS dw;   -- star schema (Gold layer, served)
CREATE SCHEMA IF NOT EXISTS etl;  -- pipeline audit / data quality / run log

-- ---------------------------------------------------------------------
-- Dimensions
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dw.dim_date (
    date_key         INTEGER PRIMARY KEY,           -- yyyymmdd of week start
    week_id          SMALLINT NOT NULL UNIQUE,      -- DFF week number (1..400)
    week_start_date  DATE     NOT NULL,
    week_end_date    DATE     NOT NULL,
    year             SMALLINT NOT NULL,
    quarter          SMALLINT NOT NULL CHECK (quarter BETWEEN 1 AND 4),
    month            SMALLINT NOT NULL CHECK (month BETWEEN 1 AND 12),
    month_name       TEXT     NOT NULL,
    iso_week         SMALLINT NOT NULL,
    is_holiday_week  BOOLEAN  NOT NULL,
    holiday_name     TEXT
);

CREATE TABLE IF NOT EXISTS dw.dim_product (
    product_key          BIGINT PRIMARY KEY,        -- = UPC (durable source key)
    upc                  BIGINT NOT NULL UNIQUE,
    com_code             INTEGER,
    descrip              TEXT,
    descrip_clean        TEXT,
    size_raw             TEXT,
    size_oz              NUMERIC(8,2),
    size_kind            TEXT,
    case_pack            INTEGER,
    nitem                BIGINT,
    manufacturer_code    BIGINT,
    brand                TEXT NOT NULL,
    brand_source         TEXT NOT NULL,
    brand_confidence     TEXT NOT NULL CHECK (brand_confidence IN ('high','medium','low')),
    is_discontinued      BOOLEAN,
    is_trial_size        BOOLEAN,
    is_combo_store_only  BOOLEAN,
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The DFF data has no customer identifiers; the store is the finest
-- "customer" grain available (the retailer outlet a CPG brand sells into).
CREATE TABLE IF NOT EXISTS dw.dim_store (
    store_key          INTEGER PRIMARY KEY,
    store_name         TEXT NOT NULL,
    first_week_id      SMALLINT,
    last_week_id       SMALLINT,
    first_active_date  DATE,
    last_active_date   DATE,
    weeks_active       INTEGER,
    products_carried   INTEGER,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dw.dim_promotion (
    promo_key    SMALLINT PRIMARY KEY,
    promo_type   TEXT NOT NULL UNIQUE,
    sale_codes   TEXT NOT NULL,
    description  TEXT NOT NULL,
    is_promo     BOOLEAN NOT NULL
);

-- ---------------------------------------------------------------------
-- Fact table: grain = one product x store x week.
-- Range-partitioned by year on date_key, so an incremental reload of a
-- year swaps in a freshly loaded partition (no row-by-row deletes), and queries
-- filtered by date only scan the relevant partitions.
-- Partitions are created by the loader (pipeline/warehouse/load.py).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dw.fact_sales (
    date_key          INTEGER  NOT NULL REFERENCES dw.dim_date (date_key),
    store_key         INTEGER  NOT NULL REFERENCES dw.dim_store (store_key),
    product_key       BIGINT   NOT NULL REFERENCES dw.dim_product (product_key),
    promo_key         SMALLINT NOT NULL REFERENCES dw.dim_promotion (promo_key),
    week_id           SMALLINT NOT NULL,
    units_sold        INTEGER  NOT NULL CHECK (units_sold >= 0),
    bundle_qty        SMALLINT NOT NULL CHECK (bundle_qty >= 1),
    bundle_price      NUMERIC(10,2) NOT NULL CHECK (bundle_price > 0),
    unit_price        NUMERIC(12,4) NOT NULL,
    unit_cost         NUMERIC(12,4) NOT NULL,
    gross_margin_pct  NUMERIC(6,2)  NOT NULL,
    revenue           NUMERIC(14,4) NOT NULL,
    cost_of_goods     NUMERIC(14,4) NOT NULL,
    gross_profit      NUMERIC(14,4) NOT NULL,
    is_promo          BOOLEAN  NOT NULL,
    PRIMARY KEY (date_key, store_key, product_key)
) PARTITION BY RANGE (date_key);

-- ---------------------------------------------------------------------
-- ETL audit tables
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS etl.pipeline_runs (
    id           BIGSERIAL PRIMARY KEY,
    run_id       TEXT NOT NULL,
    stage        TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('success','failed','skipped')),
    started_at   TIMESTAMPTZ NOT NULL,
    finished_at  TIMESTAMPTZ NOT NULL,
    seconds      NUMERIC(10,2),
    metrics      JSONB,
    error        TEXT
);
CREATE INDEX IF NOT EXISTS ix_pipeline_runs_run ON etl.pipeline_runs (run_id, stage);

CREATE TABLE IF NOT EXISTS etl.dq_results (
    id           BIGSERIAL PRIMARY KEY,
    run_id       TEXT NOT NULL,
    dataset      TEXT NOT NULL,
    check_name   TEXT NOT NULL,
    check_kind   TEXT NOT NULL CHECK (check_kind IN ('record_rule','dataset_check')),
    severity     TEXT NOT NULL,
    passed       BOOLEAN NOT NULL,
    observed     TEXT,
    threshold    TEXT,
    recorded_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, dataset, check_name)
);

CREATE TABLE IF NOT EXISTS etl.load_audit (
    id              BIGSERIAL PRIMARY KEY,
    run_id          TEXT NOT NULL,
    table_name      TEXT NOT NULL,
    partition_year  SMALLINT,
    rows_loaded     BIGINT NOT NULL,
    revenue_sum     NUMERIC(18,4),
    seconds         NUMERIC(10,2),
    loaded_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
