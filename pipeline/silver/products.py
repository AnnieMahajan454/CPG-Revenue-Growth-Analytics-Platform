"""Silver transformation for the product master (Dominick's upccer).

The product master is tiny (~490 rows), so after the Spark typing/validation
step the standardisation runs in pandas and reuses the brand and size parsing
logic that already existed in the analytics layer (``src/features.py``),
including the DESCRIP-rule vs manufacturer-block brand cross-check from
``notebooks/02_eda.ipynb``. Re-implementing it in Spark would add code without
any scalability benefit.
"""
from __future__ import annotations

import logging

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from ..config import Settings
from ..quality.report import build_report, write_report
from ..quality.rules import compile_rules, evaluate_dataset_checks
from ..state import StateStore, utc_now
from .product_standardize import standardize_products
from .common import (add_reject_reasons, cast_with_flag, dedupe_latest, path_exists,
                     reason_counts, violation_metrics)

log = logging.getLogger(__name__)

PRODUCT_COLUMNS = [
    "upc", "com_code", "descrip", "descrip_clean", "size_raw", "size_oz", "size_kind",
    "case_pack", "nitem", "manufacturer_code", "brand", "brand_source", "brand_confidence",
    "is_discontinued", "is_trial_size", "is_combo_store_only",
    "_batch_id", "_ingest_seq", "_ingested_at",
]


def run(spark: SparkSession, settings: Settings, store: StateStore, run_id: str) -> dict:
    state = store.load()
    done = set(state["silver_processed"].get("products", []))
    new = [b for b in state["bronze_batches"].get("products", []) if b not in done]
    target = settings.layer_path("silver", "products")
    if not new:
        log.info("silver products: no new bronze batches")
        return {"new_batches": 0}

    cfg = settings.rules["products"]
    rules = compile_rules(cfg["record_rules"])
    bronze = (spark.read.parquet(settings.layer_path("bronze", "products"))
              .where(F.col("_batch_id").isin(new)))

    casts = {
        "COM_CODE": cast_with_flag("COM_CODE", "com_code", "int"),
        "UPC": cast_with_flag("UPC", "upc", "bigint"),
        "CASE": cast_with_flag("CASE", "case_pack", "int"),
        "NITEM": cast_with_flag("NITEM", "nitem", "bigint"),
    }
    typed = bronze.select(
        *[c[0] for c in casts.values()],
        F.nullif(F.trim("DESCRIP"), F.lit("")).alias("descrip"),
        F.nullif(F.trim("SIZE"), F.lit("")).alias("size_raw"),
        *[c[1].alias(f"_castfail_{k}") for k, c in casts.items()],
        "_batch_id", "_ingest_seq", "_ingested_at", "_source_file",
    )
    flags = {k: F.col(f"_castfail_{k}") for k in casts}
    checked = add_reject_reasons(typed, rules, flags).cache()

    vm = violation_metrics(checked, rules, ["upc", "descrip", "size_raw"])
    rejected = checked.where(F.size("reject_reasons") > 0)
    valid = checked.where(F.size("reject_reasons") == 0)
    latest, dupes = dedupe_latest(valid, ["upc"])

    if path_exists(spark, target):  # merge with the existing snapshot
        existing = spark.read.parquet(target).select(
            "upc", "com_code", "descrip", F.col("size_raw"), "case_pack", "nitem",
            "_batch_id", "_ingest_seq", "_ingested_at")
        cols = existing.columns
        latest, _ = dedupe_latest(existing.unionByName(latest.select(cols)), ["upc"])

    base_cols = ["upc", "com_code", "descrip", "size_raw", "case_pack", "nitem",
                 "_batch_id", "_ingest_seq", "_ingested_at"]
    pdf = latest.select(base_cols).toPandas()
    std = standardize_products(pdf)[PRODUCT_COLUMNS]

    rows_rejected = rejected.count()
    metrics = {
        "generated_at": utc_now(), "rows_in": vm["rows"], "rows_valid": vm["rows"] - rows_rejected,
        "rows_rejected": rows_rejected, "duplicates_in_batch": dupes.count(),
        "duplicate_keys_after_merge": int(std["upc"].duplicated().sum()),
        "silver_rows_after_merge": len(std),
        "brand_confidence": std["brand_confidence"].value_counts().to_dict(),
        "size_kind": std["size_kind"].value_counts().to_dict(),
    }
    checks = evaluate_dataset_checks(cfg["dataset_checks"], metrics)
    report = build_report("products", run_id, metrics, vm["violations"],
                          reason_counts(rejected), checks, vm["nulls"])
    write_report(report, settings.reports_dir)

    quarantine_cols = ["upc", "descrip", "size_raw", "reject_reasons", "_batch_id", "_source_file"]
    if rows_rejected:
        (rejected.select(*quarantine_cols).withColumn("_rejected_at", F.current_timestamp())
         .write.mode("overwrite").partitionBy("_batch_id")
         .parquet(settings.layer_path("silver", "products_quarantine")))

    if report["status"] == "failed":
        checked.unpersist()
        log.error("products DQ failed: %s - Silver not modified", report["failed_error_checks"])
        return {"new_batches": len(new), "dq_status": "failed",
                "failed_checks": report["failed_error_checks"]}

    spark.createDataFrame(std).write.mode("overwrite").parquet(target)
    checked.unpersist()

    with store.transaction() as st:
        st["silver_processed"]["products"] = sorted(set(st["silver_processed"].get("products", [])) | set(new))
        st["dims_dirty"] = True
    log.info("silver products: %s products after merge (%s rejected)", len(std), rows_rejected)
    return {"new_batches": len(new), "products": len(std), "rejected": rows_rejected,
            "dq_status": report["status"]}
