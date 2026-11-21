"""Silver transformation for weekly sales movement (Dominick's wcer).

Flow for each run:

1. Read only the Bronze batches Silver has not processed yet (partition
   pruning on ``_batch_id``) - incremental, never the full Bronze history.
2. Cast raw strings to typed columns; flag values that fail to cast.
3. Evaluate the configurable record rules. Rows failing any ``reject`` rule
   go to the quarantine table with every failing reason attached.
4. De-duplicate on the business key (upc, store_id, week): within the batch
   the latest ingestion wins and older copies are quarantined; across runs the
   new rows replace older versions already in Silver (upsert semantics).
5. Standardise: unit price/cost, revenue, gross profit, promotion type,
   calendar fields.
6. Write-Audit-Publish: write the merged result for the affected year
   partitions to a staging location, run dataset-level DQ checks on it, and
   only publish to Silver (dynamic partition overwrite) if no error-level
   check failed. A failed run leaves Silver untouched and the ``dq-gate``
   stage then fails the pipeline.
"""
from __future__ import annotations

import logging
import time

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from ..config import Settings
from ..quality.report import build_report, write_report
from ..quality.rules import compile_rules, evaluate_dataset_checks
from ..state import StateStore, merge_sorted, utc_now
from .common import (add_reject_reasons, cast_with_flag, dedupe_latest, delete_path,
                     path_exists, reason_counts, violation_metrics)

log = logging.getLogger(__name__)

KEY = ["upc", "store_id", "week"]
WEEK_EPOCH = "1989-09-14"  # DFF week 1 starts on this date (manual section 5)

# Same mapping as src/data.py SALE_MAP; G is undocumented but behaves like a
# promotion, L appears once and is treated as no promotion.
PROMO_TYPE = {"B": "bonus_buy", "C": "coupon", "S": "price_reduction",
              "G": "unknown_promo", "L": "none"}

SILVER_COLUMNS = [
    "upc", "store_id", "week", "week_start_date", "year", "month",
    "units_sold", "bundle_qty", "bundle_price", "unit_price", "unit_cost",
    "gross_margin_pct", "revenue", "cost_of_goods", "gross_profit",
    "sale_code_raw", "promo_type", "is_promo",
    "_batch_id", "_ingest_seq", "_ingested_at", "_source_file",
]


def type_sales(bronze: DataFrame) -> tuple[DataFrame, dict]:
    casts = {
        "STORE": cast_with_flag("STORE", "store_id", "int"),
        "UPC": cast_with_flag("UPC", "upc", "bigint"),
        "WEEK": cast_with_flag("WEEK", "week", "int"),
        "MOVE": cast_with_flag("MOVE", "units_sold", "int"),
        "QTY": cast_with_flag("QTY", "bundle_qty", "int"),
        "PRICE": cast_with_flag("PRICE", "bundle_price", "double"),
        "PROFIT": cast_with_flag("PROFIT", "gross_margin_pct", "double"),
        "OK": cast_with_flag("OK", "ok_flag", "int"),
    }
    typed = bronze.select(
        *[c[0] for c in casts.values()],
        F.nullif(F.upper(F.trim("SALE")), F.lit("")).alias("sale_code_raw"),
        *[c[1].alias(f"_castfail_{k}") for k, c in casts.items()],
        # keep the raw text for quarantine forensics
        *[F.col(k).alias(f"raw_{k}") for k in ("STORE", "UPC", "WEEK", "MOVE", "QTY", "PRICE", "SALE", "PROFIT", "OK")],
        "_batch_id", "_ingest_seq", "_ingested_at", "_source_file",
    )
    return typed, {k: F.col(f"_castfail_{k}") for k in casts}


def standardize(valid: DataFrame) -> DataFrame:
    promo_map = F.create_map(*[x for kv in PROMO_TYPE.items() for x in (F.lit(kv[0]), F.lit(kv[1]))])
    promo_type = F.coalesce(promo_map[F.col("sale_code_raw")], F.lit("none"))
    unit_price = F.col("bundle_price") / F.col("bundle_qty")
    unit_cost = unit_price * (1 - F.col("gross_margin_pct") / 100)
    week_start = F.date_add(F.lit(WEEK_EPOCH).cast("date"), (F.col("week") - 1) * 7)
    return (
        valid.withColumn("unit_price", F.round(unit_price, 4))
        .withColumn("unit_cost", F.round(unit_cost, 4))
        .withColumn("revenue", F.round(unit_price * F.col("units_sold"), 4))
        .withColumn("cost_of_goods", F.round(unit_cost * F.col("units_sold"), 4))
        .withColumn("gross_profit", F.round(F.col("revenue") - F.col("cost_of_goods"), 4))
        .withColumn("promo_type", promo_type)
        .withColumn("is_promo", promo_type != "none")
        .withColumn("week_start_date", week_start)
        .withColumn("year", F.year(week_start))
        .withColumn("month", F.month(week_start))
        .select(SILVER_COLUMNS)
    )


def run(spark: SparkSession, settings: Settings, store: StateStore, run_id: str) -> dict:
    t0 = time.perf_counter()
    state = store.load()
    done = set(state["silver_processed"].get("sales", []))
    new = [b for b in state["bronze_batches"].get("sales", []) if b not in done]
    if not new:
        log.info("silver sales: no new bronze batches")
        return {"new_batches": 0}
    log.info("silver sales: processing %d new batch(es): %s", len(new), new)

    cfg = settings.rules["sales"]
    rules = compile_rules(cfg["record_rules"])
    target = settings.layer_path("silver", "sales")
    staging = settings.layer_path("silver", f"_staging/sales_{run_id.replace(':', '-')}")
    quarantine_path = settings.layer_path("silver", "sales_quarantine")

    bronze = (spark.read.parquet(settings.layer_path("bronze", "sales"))
              .where(F.col("_batch_id").isin(new)))
    typed, cast_flags = type_sales(bronze)
    checked = add_reject_reasons(typed, rules, cast_flags).persist()

    vm = violation_metrics(checked, rules,
                           ["store_id", "upc", "week", "units_sold", "bundle_price",
                            "gross_margin_pct", "sale_code_raw"])
    rejected = checked.where(F.size("reject_reasons") > 0)
    valid = checked.where(F.size("reject_reasons") == 0)

    # In-batch duplicates: keep the latest, quarantine the rest.
    latest, dupes = dedupe_latest(valid, KEY)
    dupes = dupes.withColumn("reject_reasons", F.array(F.lit("duplicate_in_batch")))
    # Reused by several actions below (years, staging write, orphan check, median).
    new_silver = standardize(latest).persist()

    # Which year partitions does this batch touch?
    years = sorted(r["year"] for r in new_silver.select("year").distinct().collect())

    # Merge with existing Silver rows for those years only (upsert by key).
    rows_existing = 0
    merged = new_silver
    if path_exists(spark, target) and years:
        existing = spark.read.parquet(target).where(F.col("year").isin(years)).select(SILVER_COLUMNS)
        rows_existing = existing.count()
        merged, _ = dedupe_latest(existing.unionByName(new_silver), KEY)

    # ---- WRITE (staging) ------------------------------------------------
    merged.write.mode("overwrite").partitionBy("year").parquet(staging)
    # Explicit schema: an all-rejected batch writes no files, and Spark cannot
    # infer a schema from an empty folder.
    staged = spark.read.schema(merged.schema).parquet(staging)

    # ---- AUDIT ----------------------------------------------------------
    rows_rejected = rejected.count()
    rows_dupes = dupes.count()
    rows_new_valid = vm["rows"] - rows_rejected - rows_dupes
    rows_after = staged.count()
    dup_after = staged.groupBy(KEY).count().where("count > 1").count()
    products_path = settings.layer_path("silver", "products")
    orphan_rows = 0
    if path_exists(spark, products_path):
        products = spark.read.parquet(products_path).select("upc")
        orphan_rows = new_silver.join(products, "upc", "left_anti").count()
    median_gm = new_silver.agg(F.percentile_approx("gross_margin_pct", 0.5)).first()[0]

    metrics = {
        "generated_at": utc_now(),
        "batches": new,
        "rows_in": vm["rows"],
        "rows_valid": rows_new_valid,
        "rows_rejected": rows_rejected,
        "duplicates_in_batch": rows_dupes,
        "rows_superseded": rows_existing + rows_new_valid - rows_after,
        "silver_rows_after_merge": rows_after,
        "duplicate_keys_after_merge": dup_after,
        "orphan_rows": orphan_rows,
        "median_gross_margin_pct": float(median_gm) if median_gm is not None else None,
        "years_touched": years,
    }
    checks = evaluate_dataset_checks(cfg["dataset_checks"], metrics)
    reasons = reason_counts(rejected)
    if rows_dupes:
        reasons["duplicate_in_batch"] = rows_dupes
    report = build_report("sales", run_id, metrics, vm["violations"], reasons, checks, vm["nulls"])
    write_report(report, settings.reports_dir)

    # Quarantine is written either way so failed batches can be inspected.
    q_cols = [c for c in checked.columns if c.startswith("raw_")] + \
             ["reject_reasons", "_batch_id", "_ingest_seq", "_source_file"]
    (rejected.select(q_cols).unionByName(dupes.select(q_cols))
     .withColumn("primary_reason", F.col("reject_reasons")[0])
     .withColumn("_rejected_at", F.current_timestamp())
     .write.mode("overwrite").partitionBy("_batch_id").parquet(quarantine_path))

    if report["status"] == "failed":
        checked.unpersist()
        new_silver.unpersist()
        # Do not publish. The batches stay unprocessed (picked up again once the
        # data or the rules are fixed) and the dq-gate stage fails the run.
        log.error("sales DQ failed: %s - Silver not modified; staged output kept at %s",
                  report["failed_error_checks"], staging)
        return {"new_batches": len(new), "dq_status": "failed",
                "failed_checks": report["failed_error_checks"]}

    # ---- PUBLISH --------------------------------------------------------
    staged.write.mode("overwrite").partitionBy("year").parquet(target)
    delete_path(spark, staging)
    checked.unpersist()
    new_silver.unpersist()

    with store.transaction() as st:
        st["silver_processed"]["sales"] = merge_sorted(st["silver_processed"].get("sales", []), new)
        st["pending_gold_years"] = merge_sorted(st["pending_gold_years"], years)
        st["dims_dirty"] = True
    elapsed = round(time.perf_counter() - t0, 2)
    log.info("silver sales: %s in, %s valid, %s rejected, %s dupes, years %s (%.1fs)",
             f"{vm['rows']:,}", f"{rows_new_valid:,}", f"{rows_rejected:,}", rows_dupes, years, elapsed)
    return {"new_batches": len(new), "rows_in": vm["rows"], "rows_valid": rows_new_valid,
            "rows_rejected": rows_rejected, "years_touched": years,
            "dq_status": report["status"], "seconds": elapsed}
