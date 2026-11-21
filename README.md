# CPG Data Engineering & Analytics Platform

An end-to-end batch data platform for consumer packaged goods (CPG) retail data.
It ingests **6.6 million weekly scanner records** (Dominick's Finer Foods
cereal category), moves them through a **Bronze → Silver → Gold medallion
lake** built with **PySpark**, enforces **configurable data quality rules**
with a quarantine, models a **star schema**, loads it into a **partitioned
PostgreSQL warehouse**, and orchestrates everything with **Apache Airflow** in
**Docker**. Storage and compute are modular, so the same code can target
**Amazon S3 / AWS Glue / Redshift**.

The platform grew out of an existing pricing and promotion analytics project.
That project's demand model, optimiser and Streamlit app are kept and now sit
on top of the platform as analytics consumers.

---

## Contents
1. [Business problem](#1-business-problem)
2. [Architecture](#2-architecture)
3. [Technology stack](#3-technology-stack)
4. [Data and ingestion workflow](#4-data-and-ingestion-workflow)
5. [Bronze, Silver and Gold layers](#5-bronze-silver-and-gold-layers)
6. [Warehouse schema](#6-warehouse-schema)
7. [Running the pipeline](#7-running-the-pipeline)
8. [Data quality](#8-data-quality)
9. [Sample SQL](#9-sample-sql)
10. [Performance benchmarks](#10-performance-benchmarks)
11. [Execution logs](#11-execution-logs)
12. [Testing](#12-testing)
13. [The analytics layer (original project)](#13-the-analytics-layer-original-project)
14. [Limitations and future enhancements](#14-limitations-and-future-enhancements)

---

## 1. Business problem

Revenue growth management teams at CPG manufacturers and retailers need to
answer questions such as which brands and pack sizes drive revenue, whether
promotions lift volume enough to pay for the discount, how price changes
affect units, and which stores are growing. Those answers are only as good as
the data underneath them. Retail scanner feeds arrive in batches, contain junk
rows, undocumented codes and corrections, and are too big to re-process by
hand every time.

This platform turns raw weekly scanner files into **trusted, analysis-ready
tables**:

- Every record is kept and traceable to the file and batch it came from.
- Bad records are quarantined with a reason, not silently dropped.
- Each new delivery is processed **incrementally**. Re-sending a file does
  nothing, and corrections replace old values.
- Analysts query a documented star schema with SQL, and dashboards read
  pre-aggregated marts.

## 2. Architecture

```mermaid
flowchart LR
    SRC["Source files<br/>wcer*.csv / .parquet<br/>upccer.csv"] --> LAND[landing/]
    LAND -->|"bronze_ingest<br/>(PySpark)"| BR[("Bronze<br/>raw strings + lineage<br/>by _batch_id")]
    BR -->|"silver_transform<br/>(PySpark)"| SI[("Silver<br/>typed, validated, deduped<br/>by year")]
    BR -->|failed rules| QU[("Quarantine<br/>rows + reasons")]
    SI -.->|DQ report| GATE{{data_quality_gate}}
    GATE --> GO[("Gold<br/>star schema<br/>fact by year")]
    GO -->|"warehouse_load<br/>(COPY + reconcile)"| PG[("PostgreSQL<br/>dw.fact_sales partitioned<br/>dw.dim_*  ·  marts")]
    PG --> USE["SQL analytics · Streamlit app · BI"]
    subgraph Orchestration["Apache Airflow (Docker)"]
        GATE
    end
```

Airflow DAG `cpg_medallion_pipeline`:

```
has_new_files >> bronze_ingest >> silver_transform >> data_quality_gate >> gold_build >> warehouse_load
```

The lake root is a path: `data/lake` locally, or `s3a://bucket/lake` on AWS.
Full design notes: **[docs/02_architecture.md](docs/02_architecture.md)**.

## 3. Technology stack

| Concern | Tool | Why this and not something bigger |
|---|---|---|
| Transformations | **PySpark 3.5** (local mode) | The same code runs on a cluster or AWS Glue 5.0 |
| Storage format | **Parquet**, partitioned | Columnar, compressed, partition pruning |
| Warehouse | **PostgreSQL 16** | Declarative partitioning, FKs, materialized views. Runs locally for free. |
| Orchestration | **Apache Airflow 2.10** (LocalExecutor) | Dependencies, retries, skip logic, run history |
| Data quality | Own rule engine (YAML → Spark SQL) | About 150 lines, fully explainable. No extra framework needed. |
| Packaging | **Docker / Docker Compose** | One image for Airflow, the CLI and the tests. Avoids Hadoop-on-Windows issues. |
| Cloud (optional) | **S3, Glue + Data Catalog, Redshift** | Modular: enabled by environment variables only |
| Language | Python 3.11, SQL | |
| Tests | pytest (unit + Spark integration + warehouse) | |

## 4. Data and ingestion workflow

**Dataset:** Dominick's Finer Foods cereal category, from the Kilts Center for
Marketing, University of Chicago Booth (academic use, attribution required;
the raw files are not redistributed here). See
[rawData/README.md](rawData/README.md) for the data dictionary and download link.

| File | Records | Content |
|---|---:|---|
| `wcer.csv` | 6,602,582 | weekly movement per UPC × store: units, price, bundle size, promotion code, gross margin, quality flag |
| `upccer.csv` | 490 | product master: description, size text, case pack, item code |

Workflow:

1. A file lands in `landing/`. `scripts/stage_landing.py` can deliver the real
   file whole, or in **week ranges** to simulate periodic batch deliveries.
2. `has_new_files` compares file content hashes with the manifest and
   short-circuits the run if nothing is new.
3. `bronze_ingest` stores each new file as one immutable batch.

## 5. Bronze, Silver and Gold layers

| Layer | What it holds | Key techniques |
|---|---|---|
| **Bronze** | Raw records, every column as text, plus `_batch_id`, `_source_file`, `_source_format`, `_file_sha256`, `_ingested_at`, `_ingest_seq` | Content-hash manifest (no double ingestion), hash-derived batch id (idempotent retries), schema check on header, CSV **and** Parquet input |
| **Silver** | Typed, validated, standardised sales (partitioned by year) and products, plus quarantine tables | Reads only unprocessed batches; cast-error detection; YAML rules; dedup on `(upc, store_id, week)` keeping the latest ingestion (upsert); unit price/cost/revenue/profit, promotion type, calendar fields; **write-audit-publish** (stage, check, then publish only if checks pass) |
| **Gold** | Star schema: `fact_sales` + `dim_product`, `dim_store`, `dim_date`, `dim_promotion` | Only changed year partitions rebuilt; inferred dimension members for orphan keys; holiday weeks per the DFF manual |

**Incremental processing.** A small state file next to the lake records
ingested file hashes, processed batches and which year partitions each stage
changed. Silver merges new rows only into the affected years, Gold rebuilds
only those years, and the warehouse reloads only those partitions. A second
delivery covering weeks 301–400 rewrites 3 of 9 year partitions and leaves the
rest untouched; measured timings are in §10.

> Why there is no `Dim_Customer`: the source has no customer identifiers. The
> store is the finest customer-facing grain, so it is modelled as `dim_store`
> instead of inventing customer data.

## 6. Warehouse schema

```mermaid
erDiagram
    FACT_SALES }o--|| DIM_DATE : date_key
    FACT_SALES }o--|| DIM_STORE : store_key
    FACT_SALES }o--|| DIM_PRODUCT : product_key
    FACT_SALES }o--|| DIM_PROMOTION : promo_key
    FACT_SALES {
        int date_key PK
        int store_key PK
        bigint product_key PK
        smallint promo_key FK
        int units_sold
        numeric unit_price
        numeric revenue
        numeric gross_profit
        boolean is_promo
    }
```

- `dw.fact_sales` is **range-partitioned by year**, with FKs to every
  dimension and check constraints. Secondary indexes are
  `(product_key, date_key)`, `(store_key, date_key)` and a **partial** index on
  promoted rows.
- Loading uses `COPY` into a temp table plus upsert for dimensions. For the
  fact, each changed year is a **partition swap**: `COPY` into a bare table,
  build the indexes once, then `DETACH` the old partition and `ATTACH` the new
  one, in one transaction per year. That is 14× faster than `TRUNCATE` + `COPY`
  (measured, §10). After loading, **row counts and revenue are reconciled**
  against the Gold Parquet.
- Marts: `dw.mv_brand_month_sales` and `dw.mv_promo_effectiveness`, refreshed
  concurrently.
- Audit: `etl.pipeline_runs`, `etl.dq_results`, `etl.load_audit`.

Details and design rationale: **[docs/03_warehouse_schema.md](docs/03_warehouse_schema.md)**.

## 7. Running the pipeline

**Prerequisites:** Docker Desktop (about 6 GB RAM for Docker), and the two raw
files in `rawData/` (`wcer.csv`, `upccer.csv`). See `rawData/README.md`.

```bash
# 1. configure secrets (git-ignored)
cp .env.example .env          # then set the passwords

# 2. build the image and start PostgreSQL + Airflow
docker compose build
docker compose up -d          # Airflow UI: http://localhost:8080 (admin user from .env)

# 3a. run the whole pipeline once from the CLI
docker compose run --rm pipeline python scripts/stage_landing.py
docker compose run --rm pipeline python -m pipeline.run --stage all

# 3b. ...or let Airflow run it: unpause DAG "cpg_medallion_pipeline" and trigger it

# incremental demo: first weeks 1-300, then deliver weeks 301-400
docker compose run --rm pipeline python scripts/stage_landing.py --weeks 1-300
docker compose run --rm pipeline python -m pipeline.run --stage all
docker compose run --rm pipeline python scripts/stage_landing.py --weeks 301-400 --no-products
docker compose run --rm pipeline python -m pipeline.run --stage all

# individual stages / state
docker compose run --rm pipeline python -m pipeline.run --stage silver
docker compose run --rm pipeline python -m pipeline.run --stage status

# query the warehouse
docker compose exec postgres psql -U cpg -d cpg_dw
```

CLI exit codes: `0` success, `1` failure, `3` data quality gate failed, `99`
no new files (Airflow treats 99 as *skipped*).

## 8. Data quality

Rules live in [`config/quality_rules.yaml`](config/quality_rules.yaml) and
are compiled to Spark SQL.

| Rule (sales) | Severity | Basis |
|---|---|---|
| store / UPC not null; week 1–400 | reject | key integrity, DFF manual |
| `OK = 1` | reject | the manual marks `OK = 0` rows as "trash" |
| `PRICE > 0` | reject | zero price marks weeks with no movement |
| gross margin 0–99% | reject | original cleaning rule |
| `QTY ≥ 1`, units ≥ 0 | reject | arithmetic validity |
| cast errors (`cast_error:<col>`) | reject | non-numeric text in numeric fields |
| SALE code in B/C/S/G/L, price ≤ $50 | warn | anomaly detection |
| reject rate ≤ 40%, unique key, ≥ 1 row | error (blocks publish) | batch-level health |
| orphan UPCs, median margin 5–30% | warn | referential and sanity checks |

Rejected rows go to `silver/sales_quarantine` with all reasons and their
original raw text. Every run writes a JSON and Markdown report to
`reports/data_quality/` and to `etl.dq_results`. If an error-level check fails,
Silver is not modified and `data_quality_gate` fails the DAG run. That task is
not retried.

**Full-dataset run** ([report](reports/data_quality/sales_full_load_20261121.md)):

| | Rows |
|---|---:|
| Input (Bronze) | 6,602,582 |
| Valid → Silver | **4,654,156** (70.5%) |
| Quarantined | 1,948,426 |
| ↳ `price_not_positive` (zero-movement weeks) | 1,851,380 |
| ↳ `ok_flag_not_1` | 141,285 |
| ↳ `profit_out_of_range` | 53,627 |
| Duplicate keys / orphan UPCs / null keys | 0 / 0 / 0 |

Dataset checks: reject rate 29.5% (limit 40%), median margin 16.68%, all passed.
A row can fail several rules, so the reason counts add up to more than the
number of quarantined rows.

More: **[docs/04_data_quality.md](docs/04_data_quality.md)**.

## 9. Sample SQL

Promotion effectiveness against a within-pair baseline
([`sql/analytics/03_promotion_lift.sql`](sql/analytics/03_promotion_lift.sql)):

```sql
WITH baseline AS (
    SELECT product_key, store_key, AVG(units_sold) AS base_units, AVG(unit_price) AS base_price
    FROM dw.fact_sales
    WHERE promo_key = 0
    GROUP BY product_key, store_key
    HAVING COUNT(*) >= 4
)
SELECT pr.promo_type,
       COUNT(*) AS promo_store_weeks,
       ROUND(100 * (AVG(f.units_sold) / NULLIF(AVG(b.base_units), 0) - 1), 1) AS unit_lift_pct,
       ROUND(100 * AVG(f.unit_price / NULLIF(b.base_price, 0) - 1), 1)        AS avg_price_change_pct
FROM dw.fact_sales f
JOIN baseline b          ON b.product_key = f.product_key AND b.store_key = f.store_key
JOIN dw.dim_promotion pr ON pr.promo_key = f.promo_key
WHERE f.promo_key <> 0
GROUP BY pr.promo_type
ORDER BY unit_lift_pct DESC;
```

Output on the loaded warehouse:

| promo_type | promo store-weeks | avg units (promo) | avg units (baseline) | unit lift | avg price change |
|---|---:|---:|---:|---:|---:|
| coupon | 3,195 | 141.34 | 17.68 | +699.6% | −4.5% |
| unknown_promo (G) | 6,776 | 106.31 | 15.81 | +572.3% | −26.7% |
| price_reduction | 72,831 | 91.21 | 16.94 | +438.3% | −22.8% |
| bonus_buy | 232,841 | 34.08 | 14.81 | +130.1% | −9.9% |

These are averages over promoted store-weeks compared with each pair's
non-promoted average. They are descriptive: promotions were not randomised and
cluster on high-volume products and stores, so they overstate causal lift. The
original project's fixed-effects model estimates about +53%.

Brand share of category revenue, 1989–1997 (from the `mv_brand_month_sales` mart):
Kellogg's 38.5% ($96.9M), General Mills 30.9%, Post 10.9%, Quaker 8.3%,
Ralston 4.9%, Private Label 3.6%, Nabisco 2.4%, Unknown 0.6%.

Other queries: brand revenue share by year (window `SUM OVER`), top-N products
per year (`RANK`), price-band response (`PERCENTILE_CONT`), store YoY growth
(`LAG`), holiday-week effect, product drill-down. All are in
[`sql/analytics/`](sql/analytics/).

## 10. Performance benchmarks

All numbers below were measured (12 logical CPUs, 7.6 GB Docker VM, Spark
`local[*]`). Method and raw output are in **[docs/05_benchmarks.md](docs/05_benchmarks.md)**.

**Correctness.** Silver matches the original pandas cleaning exactly:
4,654,156 rows, 486 UPCs, 93 stores, 366 weeks. Revenue differs by 1.2×10⁻⁹
relative (float32 vs float64).

| Measurement | Result |
|---|---|
| Original pandas cleaning (`load_panel` + Parquet) | 18.2 s, 1.5 GB |
| Pipeline full load (bronze + silver + gold) | 194.8 s, 3.9 GB peak |
| Incremental delta (weeks 301–400, 3 of 9 partitions) vs full rebuild | **108.9 s vs 194.8 s (−44%)** |
| Run with no new data | 19.9 s (Airflow skips it in about 2 s) |
| Warehouse fact load, 4.65M rows: TRUNCATE+COPY → partition swap | **409.3 s → 29.2 s (14× faster)** |
| Product drill-down query: without → with `(product_key, date_key)` index | 50.0 ms → **1.9 ms** |
| Brand × year revenue: fact table → materialized mart | ~1,560 ms → **0.4 ms** |
| Partition pruning (date-filtered queries) | 7 of 9 / 1 of 9 partitions scanned |

**Honest reading.** On one machine the Spark pipeline is about 10× slower
than the original pandas script for a one-off full load. It does far more work
(raw retention, 10 rules per row, quarantine, dedup, audit-before-publish, star
schema), and each stage pays JVM start-up. The measured wins are in
incremental processing, warehouse loading and query design, not raw
single-node speed.

## 11. Execution logs

Full load (`python -m pipeline.run --stage all`, abridged; complete log in
`logs/pipeline.log` when you run it):

```
stage bronze: start
bronze products: ingested /data/landing/upccer.csv -> batch affa589f080ab18a (490 rows, 6.01s)
bronze sales: ingested /data/landing/wcer.csv -> batch a204106f6dff8a6c (6,602,582 rows, 24.45s)
stage silver: start
DQ report written: /opt/project/reports/data_quality/sales_latest.json (status=passed)
silver sales: 6,602,582 in, 4,654,156 valid, 1,948,426 rejected, 0 dupes, years [1989 ... 1997] (86.4s)
stage dq-gate: success in 0.0s
gold: rebuilt dims and fact years [1989, ..., 1997] (9.7s)
dimensions upserted: {'dim_date': 400, 'dim_promotion': 5, 'dim_product': 490, 'dim_store': 93}
fact year 1992: 730,691 rows loaded into dw.fact_sales_y1992 (63.6s)
...
reconciliation passed for years [1989, 1990, 1991, 1992, 1993, 1994, 1995, 1996, 1997]
materialized views refreshed
stage load: success in 418.8s
```

That first load used TRUNCATE + COPY. After switching to the partition-swap
strategy, a reload of all years (run `reload_swap_rerun`):

```
fact year 1992: 730,691 rows loaded into dw.fact_sales_y1992 via swap (6.2s)
...
stage load: success in 44.1s
```

Airflow, run with no new files (task `has_new_files`):

```
new files in landing: none
Command exited with return code 99
Bash command returned exit code 99. Skipping.        -> all downstream tasks: skipped
```

Airflow, re-delivery of weeks 395–400 (run `manual_redelivery_weeks_395_400`,
every task `success`, about 2 minutes end to end):

```
Running command: cd /opt/project && python -m pipeline.run --run-id 'manual_redelivery_weeks_395_400' --stage silver
silver products: no new bronze batches
silver sales: processing 1 new batch(es): ['435e6c69c026ae87']
silver sales: 97,023 in, 70,176 valid, 26,847 rejected, 0 dupes, years [1997] (33.7s)
Marking task as SUCCESS. dag_id=cpg_medallion_pipeline, task_id=silver_transform
```

`etl.pipeline_runs` / `etl.load_audit` after that run: bronze 10.2 s, silver
34.3 s, gold 18.4 s, load 17.0 s. Only the 1997 partition was reloaded
(251,308 rows, 2.4 s), and the fact table stayed at 4,654,156 rows.

## 12. Testing

```bash
docker compose run --rm pipeline pytest                      # everything
docker compose run --rm pipeline pytest tests/pipeline -m "not spark"   # fast unit tests
pytest -m "not spark and not warehouse"                      # on the host, without Spark
```

| Suite | Covers |
|---|---|
| `tests/pipeline/test_rules.py` | rule compiler, invalid configs, dataset-check maths |
| `tests/pipeline/test_config_state_dates.py` | env-var config, no secrets in config, state store atomicity, content hashing, date dimension vs the DFF manual, brand standardisation (**regression: reproduces the original `brand_mapping.csv` exactly**) |
| `tests/pipeline/test_pipeline_spark.py` | Bronze idempotency (same content under a new name is skipped), Parquet input, schema mismatch, quarantine reasons, bundle pricing maths, incremental upsert that touches only the changed year, star-schema referential integrity, failed DQ blocks publishing |
| `tests/pipeline/test_warehouse.py` | load into a separate test database, FK/PK integrity, reconciliation, idempotent re-load |
| `tests/test_*.py` (original) | demand simulation, optimiser, scenarios, upload scoring |

Latest run inside the Docker image: **96 passed** (36 pipeline tests,
including 2 against a real PostgreSQL, plus the original 60).

## 13. The analytics layer (original project)

The original pricing and promotion engine is unchanged and still runs:

- **Demand model** (`notebooks/03_demand_estimation.ipynb`): log-log
  fixed-effects regression on the brand × size × store × week panel.
  Own-price elasticity β = **−1.73**, promotion coefficient θ = **0.427**
  (≈ +53% units), within-R² ≈ 0.75 ([reports/demand_model_summary.md](reports/demand_model_summary.md)).
  Robustness: store-week FE −1.81, Hausman IV −1.78
  ([reports/iv_sensitivity_summary.md](reports/iv_sensitivity_summary.md)).
- **Optimiser, simulator and A/B test planner**: `src/optimization.py`,
  `src/simulation.py`, `notebooks/05_ab_testing_design.ipynb`.
- **Streamlit app**: `streamlit run app.py` (requirements in `requirements.txt`).

The notebooks still read `rawData/` directly. Pointing them at the Silver and
Gold tables is listed below as future work.

## 14. Limitations and future enhancements

**Limitations (stated plainly)**
- The source is a single historical extract (1989–1997). Batch deliveries are
  simulated by splitting the real file by week range. No synthetic rows are added.
- Spark runs in local mode on one machine. At 6.6M rows a single-node Spark job
  has more fixed overhead than pandas (see §10). Spark's value here is that the
  same code scales out on a cluster or Glue, not raw speed on a laptop.
- The AWS path (S3, Glue, Catalog, Redshift) is implemented as code and
  documentation but **has not been deployed to a real AWS account**.
- Promotion lift figures are descriptive comparisons, not causal estimates.

**Future enhancements**
- Point the demand-model notebooks and Streamlit app at the Gold tables / marts.
- Add Type 2 history to `dim_product` if a product master with effective dates becomes available.
- Run the Glue job and MWAA DAG on AWS and measure cost and runtime.
- Add CI (GitHub Actions) running the Docker test suite on every push.
- Add the DFF store demographics file (`demo.dta`) as store attributes.
- Data contracts / schema registry for upstream feeds; alerting through SNS or Slack from the Airflow failure callback.

---

*Data: Dominick's Finer Foods, courtesy of the James M. Kilts Center for
Marketing, University of Chicago Booth School of Business.*
