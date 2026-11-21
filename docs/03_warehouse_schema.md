# Warehouse Schema (PostgreSQL)

DDL: [`sql/warehouse/01_schema.sql`](../sql/warehouse/01_schema.sql),
[`02_indexes.sql`](../sql/warehouse/02_indexes.sql),
[`03_marts.sql`](../sql/warehouse/03_marts.sql).
The loader applies all three idempotently before every load.

## Star schema

```mermaid
erDiagram
    FACT_SALES }o--|| DIM_DATE : date_key
    FACT_SALES }o--|| DIM_STORE : store_key
    FACT_SALES }o--|| DIM_PRODUCT : product_key
    FACT_SALES }o--|| DIM_PROMOTION : promo_key

    FACT_SALES {
        int date_key PK,FK
        int store_key PK,FK
        bigint product_key PK,FK
        smallint promo_key FK
        smallint week_id
        int units_sold
        smallint bundle_qty
        numeric bundle_price
        numeric unit_price
        numeric unit_cost
        numeric gross_margin_pct
        numeric revenue
        numeric cost_of_goods
        numeric gross_profit
        boolean is_promo
    }
    DIM_DATE {
        int date_key PK
        smallint week_id UK
        date week_start_date
        date week_end_date
        smallint year
        smallint quarter
        smallint month
        boolean is_holiday_week
        text holiday_name
    }
    DIM_PRODUCT {
        bigint product_key PK
        bigint upc UK
        text descrip_clean
        numeric size_oz
        text size_kind
        bigint manufacturer_code
        text brand
        text brand_source
        text brand_confidence
        boolean is_discontinued
    }
    DIM_STORE {
        int store_key PK
        text store_name
        date first_active_date
        date last_active_date
        int weeks_active
        int products_carried
    }
    DIM_PROMOTION {
        smallint promo_key PK
        text promo_type UK
        text sale_codes
        boolean is_promo
    }
```

**Grain of `fact_sales`:** one row per product (UPC) × store × DFF week, for
rows that passed every Silver reject rule.

## Physical design

| Choice | Why |
|---|---|
| `fact_sales` range-partitioned by year on `date_key` (one partition per year, 1989–1997) | An incremental reload of a year swaps in a freshly loaded partition (`COPY` into a bare table, index it, `DETACH`/`ATTACH`), with no slow row-by-row `DELETE` and no table bloat. Date-filtered queries scan only the relevant partitions (partition pruning, measured in [05_benchmarks.md](05_benchmarks.md)). |
| PK `(date_key, store_key, product_key)` | Enforces the grain. Date first, because most analytical filters are date ranges. |
| Index `(product_key, date_key)` | Product drill-downs ("weekly sales of UPC X in 1994") |
| Index `(store_key, date_key)` | Store scorecards |
| Partial index `(promo_key, date_key) WHERE promo_key <> 0` | About 7% of rows are promoted, so the index stays small and avoids indexing the 93% of non-promo rows |
| `NUMERIC` for money | Exact decimal arithmetic for revenue and profit sums (no float rounding drift) |
| Foreign keys to all four dimensions, plus check constraints (`units_sold >= 0`, `bundle_qty >= 1`, `bundle_price > 0`) | The warehouse enforces integrity itself instead of trusting the loader |
| Durable natural keys (UPC, store number, yyyymmdd) | Stable integers from the source. No surrogate lookup at load time and no key drift between incremental runs (see [02_architecture.md](02_architecture.md#gold-star-schema)). |

## Marts (materialized views)

| View | Content | Refresh |
|---|---|---|
| `dw.mv_brand_month_sales` | Brand × year × month: units, revenue, gross profit, promo revenue share, active products/stores | `REFRESH … CONCURRENTLY` after each load (unique index present) |
| `dw.mv_promo_effectiveness` | Brand × promo type: average weekly units in promoted weeks vs the same product-store pair's non-promoted weeks | same |

## ETL audit schema

| Table | Content |
|---|---|
| `etl.pipeline_runs` | One row per stage run: run id, stage, status, start/end, seconds, metrics (JSONB), error |
| `etl.dq_results` | Every record rule and dataset check of every run, with observed value and threshold |
| `etl.load_audit` | Every fact partition load: run id, year, rows, seconds |

## Analytical queries

[`sql/analytics/`](../sql/analytics/) contains seven queries that exercise the
schema. Each is commented and runnable:

| File | Technique |
|---|---|
| `01_revenue_by_brand_year.sql` | joins, aggregation, share-of-total with a window `SUM() OVER (PARTITION BY year)`, partition pruning |
| `02_top_products_per_year.sql` | CTE + `RANK() OVER` top-N per group |
| `03_promotion_lift.sql` | within-pair baseline CTE, `HAVING`, ratio metrics |
| `04_price_band_response.sql` | `PERCENTILE_CONT` median per pair, `CASE` bucketing |
| `05_store_yoy_growth.sql` | `LAG()` with a named `WINDOW` |
| `06_holiday_week_effect.sql` | two-level aggregation, join to the date dimension |
| `07_product_drilldown.sql` | selective lookup served by `(product_key, date_key)` |

Run one:

```bash
docker compose exec postgres psql -U "$POSTGRES_USER" -d cpg_dw -f /dev/stdin < sql/analytics/03_promotion_lift.sql
```
