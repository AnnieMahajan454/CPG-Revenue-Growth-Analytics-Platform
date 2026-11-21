# Architecture

## 1. Overview

```mermaid
flowchart LR
    subgraph Sources
        A1[wcer*.csv / .parquet<br/>weekly UPC x store movement]
        A2[upccer*.csv<br/>product master]
    end
    subgraph Lake["Data lake (local disk or Amazon S3) - Parquet"]
        L[landing/]
        B[(bronze/<br/>raw strings + lineage<br/>partitioned by _batch_id)]
        S[(silver/<br/>typed, validated, deduplicated<br/>sales partitioned by year)]
        Q[(silver/*_quarantine<br/>rejected rows + reasons)]
        G[(gold/<br/>star schema<br/>fact partitioned by year)]
        ST[[_state/pipeline_state.json<br/>manifest + change tracking]]
    end
    subgraph Warehouse["PostgreSQL (optional: Amazon Redshift)"]
        DW[(dw.fact_sales partitioned by year<br/>dw.dim_* , materialized marts)]
        ETL[(etl.pipeline_runs<br/>etl.dq_results<br/>etl.load_audit)]
    end
    R[reports/data_quality/*.json, *.md]
    APP[Analytics consumers<br/>SQL, Streamlit app, BI]

    A1 --> L
    A2 --> L
    L -- "bronze_ingest (PySpark)" --> B
    B -- "silver_transform (PySpark)" --> S
    B -- "failed rules" --> Q
    S -- "gold_build (PySpark)" --> G
    G -- "warehouse_load (COPY)" --> DW
    S -. "DQ report" .-> R
    R -. "data_quality_gate" .-> G
    DW --> APP
    ST -.- B & S & G & DW
```

Airflow runs the same CLI stages as tasks:

```
has_new_files >> bronze_ingest >> silver_transform >> data_quality_gate >> gold_build >> warehouse_load
```

## 2. Folder structure

```
.
├── pipeline/                    # NEW - data engineering package
│   ├── config.py                # YAML config + ${ENV:-default} resolution
│   ├── logging_config.py        # stdout + rotating file, run id on every line
│   ├── spark.py                 # SparkSession factory (local / S3)
│   ├── state.py                 # ingestion manifest, change tracking, run history
│   ├── run.py                   # CLI: python -m pipeline.run --stage ...
│   ├── bronze/ingest.py         # landing -> bronze
│   ├── silver/                  # bronze -> silver (+ quarantine, DQ)
│   │   ├── common.py            #   casting, rule evaluation, dedup helpers
│   │   ├── sales.py             #   weekly movement
│   │   ├── products.py          #   product master (Spark part)
│   │   └── product_standardize.py # brand/size standardisation (pandas, re-uses src/features.py)
│   ├── quality/                 # rule compiler, dataset checks, report writer
│   ├── gold/                    # star schema build + date dimension
│   └── warehouse/load.py        # gold -> PostgreSQL, reconciliation, marts
├── config/
│   ├── pipeline.yaml            # paths, Spark, warehouse (no secrets)
│   └── quality_rules.yaml       # record rules + dataset checks
├── sql/
│   ├── warehouse/               # DDL: schema, indexes, materialized views
│   └── analytics/               # 7 analytical queries
├── airflow/dags/cpg_pipeline_dag.py
├── docker/                      # Dockerfile, Postgres init script
├── docker-compose.yml
├── aws/                         # Glue job, Glue catalog setup, Redshift DDL
├── scripts/                     # stage_landing.py, benchmark.py, benchmark_sql.py
├── tests/pipeline/              # NEW - pipeline unit + integration tests
│
├── src/, notebooks/, app.py, pages/   # ORIGINAL analytics layer (unchanged)
├── data/processed/              # ORIGINAL small artifacts used by the app
└── reports/, docs/
```

## 3. Layers

### Landing

Files are dropped into `landing/`, for example by `scripts/stage_landing.py`,
an upstream SFTP job or an S3 upload. Files are written under a temporary name
and renamed when complete, so the pipeline never reads a half-written file.

### Bronze: raw, append-only, replayable

- Every new file becomes one batch. All source columns are stored **as
  strings**, exactly as received. Casting happens later, so a malformed value
  is kept and can be inspected instead of being lost at read time.
- Lineage columns: `_batch_id`, `_source_file`, `_source_format` (csv/parquet),
  `_file_sha256`, `_ingested_at`, `_ingest_seq`.
- Stored as Parquet partitioned by `_batch_id`.
- **Duplicate prevention**: the SHA-256 of each file is recorded in the
  manifest. The same content is never ingested twice, even under a new name.
  The batch id is derived from the hash, so a retry after a crash overwrites
  the same partition instead of adding a second copy.
- **Schema check**: a file missing required columns fails with
  `SchemaMismatchError`. Unexpected extra columns are logged and ignored.

### Silver: typed, validated, conformed

- Reads **only the Bronze batches it has not processed** (partition pruning on
  `_batch_id`).
- Casts to proper types and flags values that fail to cast (`cast_error:<COL>`).
- Evaluates the record rules from `config/quality_rules.yaml`. A row failing
  any `reject` rule goes to `silver/sales_quarantine` with **all** its reasons
  and its original raw values.
- De-duplicates on the business key `(upc, store_id, week)`: the highest
  `_ingest_seq` wins. Older copies in the same batch are quarantined as
  `duplicate_in_batch`. A newer batch that re-sends an existing key replaces it
  (upsert), which handles late corrections.
- Standardises: `unit_price = PRICE / QTY`, `unit_cost`, `revenue`,
  `cost_of_goods`, `gross_profit`, `promo_type` / `is_promo` from the SALE
  code, and `week_start_date` / `year` / `month` from the DFF week number.
- **Write-Audit-Publish**: the merged result for the affected `year`
  partitions is written to a staging folder and the dataset checks run on it.
  It is published to Silver (dynamic partition overwrite) only if no
  error-level check failed. A failed batch leaves Silver untouched and stays
  "unprocessed", so it is picked up again once the data or the rules are fixed.
- The product master (490 rows) gets the same typing, rules and dedup in Spark.
  Brand and size standardisation then runs in pandas, re-using `src/features.py`.

### Gold: star schema

| Table | Grain / key | Notes |
|---|---|---|
| `fact_sales` | product × store × week; PK `(date_key, store_key, product_key)` | Measures: units, bundle and unit price, unit cost, margin %, revenue, COGS, gross profit, `is_promo`. Partitioned by `year`. |
| `dim_product` | `product_key` = UPC | Brand (with source and confidence), size in oz, size kind, manufacturer block, discontinued / trial / combo-store flags. Includes *inferred members* for UPCs that appear in sales but not in the product master. |
| `dim_store` | `store_key` = DFF store number | Active date range, weeks active, products carried. This stands in for a customer dimension (see the audit). |
| `dim_date` | `date_key` = yyyymmdd of week start | 400 DFF weeks, calendar attributes, holiday weeks from the DFF manual's list. |
| `dim_promotion` | `promo_key` 0–4 | none, bonus_buy (B), price_reduction (S), coupon (C), unknown_promo (G). |

**Keys.** The source system already has stable integer identifiers (UPC, store
number, week), so these are used as durable keys. Generated surrogate keys
would need a lookup and would have to stay stable across incremental runs,
which adds complexity with no benefit here. Dimensions are **Type 1**: the
source carries no attribute history, so there is nothing to version.

### Warehouse (PostgreSQL)

- DDL in `sql/warehouse/`, applied idempotently on every load.
- `dw.fact_sales` is **range-partitioned by year** on `date_key`. Foreign keys
  point to all four dimensions. Check constraints cover units, quantity and price.
- Loading:
  - Dimensions: `COPY` into a temp table, then `INSERT … ON CONFLICT DO UPDATE`.
  - Fact: for each changed year, a **partition swap**. Stream the Gold Parquet
    with `COPY` into a bare staging table (no indexes, no FKs), build the PK and
    indexes once, then `DETACH` the old partition and `ATTACH` the new one.
    `ATTACH` validates the foreign keys with one set-based check. It runs in one
    transaction per year, so readers never see a half-loaded year, and re-running
    gives the same result. `load_strategy: truncate` (TRUNCATE + COPY into the
    live partition) is kept for comparison; it was 14× slower
    ([benchmarks](05_benchmarks.md#4-warehouse-load-strategy)).
- **Reconciliation**: row count and revenue per year are compared between the
  Gold Parquet and PostgreSQL. A mismatch fails the stage.
- Materialized marts (`mv_brand_month_sales`, `mv_promo_effectiveness`) are
  refreshed `CONCURRENTLY` after each load.
- The `etl` schema records every stage run (`pipeline_runs`), every DQ result
  (`dq_results`) and every partition load (`load_audit`).

## 4. Incremental processing: how change propagates

`_state/pipeline_state.json` (stored next to the lake, so on S3 when the lake
is on S3) holds:

| Key | Written by | Read by | Meaning |
|---|---|---|---|
| `files` | bronze | bronze | SHA-256 → batch. Prevents re-ingesting a file. |
| `bronze_batches` | bronze | silver | Batches available |
| `silver_processed` | silver | silver | Batches already in Silver |
| `pending_gold_years` | silver | gold | Year partitions Silver rewrote |
| `pending_load_years` | gold | load | Year partitions Gold rewrote |
| `dims_dirty`, `dims_pending_load` | silver/gold | gold/load | Dimensions need a rebuild or reload |

Each stage clears only what it finished. If the loader crashes after loading
1993 but before 1994, the next run reloads only 1994. State is written with
write-then-rename, so a crash cannot leave a half-written state file.

## 5. Orchestration (Airflow)

- DAG `cpg_medallion_pipeline`: `@daily`, `catchup=False`, `max_active_runs=1`
  (two runs must never write the same partitions).
- `has_new_files` exits with code 99 when nothing new has landed. BashOperator
  maps that to *skipped*, and the rest of the run is skipped.
- Retries: 2, with exponential backoff, for I/O and database steps. **No
  retries for the data quality gate**, because re-running it cannot fix bad data.
- An `on_failure_callback` logs the task, try number and log URL. This is the
  hook point for Slack, email or SNS alerts.
- Every task calls the same CLI used locally, so a task can be reproduced
  outside Airflow with `docker compose run --rm pipeline python -m pipeline.run --stage <stage>`.

## 6. AWS mapping (optional, modular)

| Local | AWS |
|---|---|
| `data/lake` on disk / Docker volume | `s3://<bucket>/lake` (`LAKE_ROOT=s3a://…`). Spark uses `hadoop-aws`, the state store uses `s3fs`. |
| PySpark local mode | AWS Glue 5.0 job (`aws/glue/glue_pipeline_job.py`) running the same stage functions |
| Parquet folders | Glue Data Catalog tables via crawlers (`aws/glue/setup_catalog.py`), queryable from Athena / Redshift Spectrum |
| PostgreSQL | Amazon Redshift (`aws/redshift/schema.sql`: `DISTSTYLE ALL` dims, `DISTKEY(product_key)` + `SORTKEY(date_key)` fact) |
| Airflow in Docker | Amazon MWAA (same DAG) |

Nothing in the pipeline imports AWS libraries unless the lake path is an S3
URI. The project runs fully locally with no cloud account. The AWS components
are provided as code and instructions but **have not been deployed or tested
against a real AWS account**; see [aws/README.md](../aws/README.md).
