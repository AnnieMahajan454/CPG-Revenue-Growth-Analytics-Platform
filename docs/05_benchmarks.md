# Performance Benchmarks

Every number on this page was measured on the machine below. The raw outputs
are committed in [`reports/benchmarks/results_latest.json`](../reports/benchmarks/results_latest.json)
(pipeline vs legacy) and [`reports/benchmarks/sql_results_latest.json`](../reports/benchmarks/sql_results_latest.json)
(SQL). Re-run them with:

```bash
docker compose run --rm pipeline python scripts/benchmark.py --scenarios legacy full incremental parity
docker compose run --rm pipeline python scripts/benchmark_sql.py --repeat 5
```

## Environment

| | |
|---|---|
| Host | Windows 11 laptop, Docker Desktop (WSL2 backend), **12 logical CPUs, 7.6 GB RAM given to Docker** |
| Runtime | Python 3.11.11, pandas 2.1.4, pyarrow 16.1.0, PySpark 3.5.3 `local[*]`, driver memory 3 GB, OpenJDK 17 |
| Warehouse | PostgreSQL 16 (container): `shared_buffers=512MB`, `work_mem=64MB` |
| Storage | Lake and raw files on a Docker named volume (ext4). Legacy and pipeline read the same copy of `wcer.csv`. |
| Method | Each step runs as its own process. Wall-clock time; peak memory is the **PSS** (proportional set size) of the whole process tree (Python + JVM), sampled every 0.2 s. Single run per step. |

## 1. Correctness: legacy vs pipeline parity

The legacy path is `src/data.py::load_panel`, the original project's pandas
cleaning (the same filters as `notebooks/01_data_cleaning.ipynb`). It is
compared with the pipeline's Silver sales table:

| | Legacy (pandas) | Pipeline (Silver) |
|---|---:|---:|
| Rows | 4,654,156 | 4,654,156 |
| Distinct UPCs / stores / weeks | 486 / 93 / 366 | 486 / 93 / 366 |
| Total revenue | $251,632,902.18 | $251,632,901.87 |

Row counts and dimensions match exactly. Revenue differs by 1.2 × 10⁻⁹
relative ($0.31 over $251.6M). The legacy code computes in `float32`, while the
pipeline uses `float64` rounded to 4 decimals.

## 2. End-to-end processing time: legacy vs pipeline

| Step | Time | Peak memory (PSS) |
|---|---:|---:|
| **Legacy**: `load_panel` + write Parquet | **18.2 s** | 1.5 GB |
| **Pipeline full load**: bronze | 43.5 s | 3.7 GB |
| silver (types, 10 rules, quarantine, dedup, write-audit-publish) | 118.4 s | 3.9 GB |
| gold (star schema) | 32.9 s | 2.8 GB |
| **Pipeline total** (bronze + silver + gold) | **194.8 s** | 3.9 GB |
| Warehouse load, 4.65M fact rows (`swap` strategy, see §4) | 44.1 s | n/a |

**The single-machine pipeline is about 10× slower than the original pandas
script for a one-off full load, and it uses more memory.** That is expected,
and it is reported here rather than hidden:

- The pipeline does much more work than the legacy script. It keeps a raw copy
  of every record (Bronze), evaluates 10 rules per row, writes 1.95M rejected
  rows with their reasons to quarantine, deduplicates on the business key
  (a window sort), stages and audits before publishing, and builds five
  star-schema tables.
- Each stage starts its own JVM (about 5–7 s, see the "no new data" row below)
  and writes Parquet twice (staging, then publish).
- 6.6M rows fit in memory on one machine, which is exactly where pandas is
  strongest. Spark's advantage is that the same code runs on a cluster or AWS
  Glue when the data no longer fits in one process. That was not measured here.

## 3. Incremental processing

The real file is delivered in two batches: weeks 1–300, then weeks 301–400
(1,682,275 raw rows, starting 1995-06-15, so they touch 3 of the 9 year partitions). A third run
finds nothing new.

| Run | bronze | silver | gold | Total |
|---|---:|---:|---:|---:|
| Initial: weeks 1–300 | 34.5 s | 94.9 s | 34.9 s | 164.3 s |
| Delta: weeks 301–400 | 23.2 s | 59.2 s | 26.6 s | **108.9 s** |
| No new data | 7.0 s | 6.8 s | 6.2 s | **19.9 s** |
| *Reprocessing all 400 weeks from scratch instead (§2)* | 43.5 s | 118.4 s | 32.9 s | *194.8 s* |

- The delta run takes 109 s against 195 s for a full rebuild, **44% less
  time**. Silver only merges into the 1995–1997 partitions, and the other six
  years are not read or rewritten.
- With no new data the pipeline does no data work: about 20 s, which is three
  JVM start-ups. In Airflow the `has_new_files` check skips the Spark stages
  entirely (about 2 s).
- The saving grows with history: a delta's cost depends on the partitions it
  touches, while a full rebuild's cost grows with all data ever received.

Re-delivery through Airflow (real rows from weeks 395–400 sent again as a new
file, run `manual_redelivery_weeks_395_400`): 97,023 rows in, **70,176 existing
rows replaced** (upsert), only 1997 rebuilt, and the 1997 partition reloaded in
2.4 s. The warehouse total stayed at 4,654,156 rows and $251,632,901.87.

## 4. Warehouse load strategy

Both strategies reload the same 9 year partitions (4,654,156 rows) on the same
warehouse state, one transaction per year:

| Strategy | How | Fact load (9 years) | Load stage total |
|---|---|---:|---:|
| `truncate` | `TRUNCATE` partition, `COPY` into the live, indexed, FK-constrained table | 409.3 s | 430.0 s |
| `swap` (default) | `COPY` into a bare table, then build PK + 3 indexes, then `DETACH` old / `ATTACH` new partition | **29.2 s** | **44.1 s** |

**The fact load is 14× faster** with `swap`. With `truncate`, every row
updates 4 B-tree indexes and fires 4 foreign-key trigger checks as it arrives.
With `swap`, the indexes are built once by sorting, and `ATTACH PARTITION`
validates the foreign keys with one set-based query. Both are atomic per year
and idempotent, and reconciliation passed after every load. (The first full
load used `truncate` and took 418.8 s, which is what prompted this change.)

## 5. SQL query performance (4,654,156 fact rows, 9 partitions)

Median of 5 `EXPLAIN ANALYZE` executions. The "without" column drops the 3
secondary fact indexes inside a transaction that is rolled back afterwards.

| Query | With indexes | Without secondary indexes | Partitions scanned | Fact access path (indexed) |
|---|---:|---:|---:|---|
| 01 revenue by brand/year (date filter 1990–96) | 1,684 ms | 1,670 ms | **7 of 9** | Seq Scan |
| 02 top products per year | 1,249 ms | 1,439 ms | 9 | Seq Scan |
| 03 promotion lift | 1,694 ms | 1,652 ms | 9 | Bitmap Heap Scan + Seq Scan |
| 04 price-band response (`PERCENTILE_CONT`) | 14,287 ms | 13,381 ms | 9 | Seq Scan |
| 05 store YoY growth | 1,109 ms | 1,146 ms | 9 | Seq Scan |
| 06 holiday-week effect | 1,047 ms | 1,017 ms | 9 | Seq Scan |
| 07 product drill-down (1 UPC, 1 year) | **1.9 ms** | 50.0 ms | **1 of 9** | Bitmap Heap Scan |

What this shows:

- **Partition pruning works.** Query 01 skips 1989 and 1997. Query 07 reads one
  partition out of nine, with or without indexes.
- **The secondary indexes pay off for selective lookups only.** The drill-down
  is 26× faster with `(product_key, date_key)`. The analytical queries
  aggregate most of the table, so PostgreSQL correctly prefers sequential
  scans and the indexes make no measurable difference (differences of ±10% are
  run-to-run noise). They are kept because dashboards issue many drill-downs.
- **Pre-aggregation is the lever for scans.** Brand × year revenue takes about
  1,560 ms from `fact_sales` and **0.4 ms** from the 704-row
  `mv_brand_month_sales` mart (3 runs each; first mart run 2.4 ms).
- Query 04 is slow (14 s) because it computes a median per product-store pair
  (36k groups). It is an analysis query rather than a dashboard query. It would
  be a candidate for its own mart if it were run often.

## What was not measured

- Multi-node Spark, AWS Glue or Redshift performance (not deployed).
- Repeated runs with variance: pipeline timings are single runs, and SQL
  timings are medians of 5.
- Memory usage of PostgreSQL during loads.
