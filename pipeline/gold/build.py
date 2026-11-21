"""Gold layer: star schema for analytics.

    fact_sales  (grain: one product x store x week)
       |-- dim_product    (product_key = UPC)
       |-- dim_store      (store_key = DFF store id)
       |-- dim_date       (date_key = yyyymmdd of week start)
       |-- dim_promotion  (promo_key, from the SALE code)

Keys: the source system already provides stable integer identifiers (UPC,
store number, week number), so they are used directly as durable keys rather
than generating surrogate sequences that would have to be looked up and kept
stable across incremental runs. Dimensions are Type 1 (latest attributes
overwrite older ones) because the source carries no attribute history.

Incremental behaviour: the fact table is partitioned by year and only the
years Silver marked as changed are rebuilt. Dimensions are small and are
rebuilt in full whenever their inputs change.
"""
from __future__ import annotations

import logging
import time

import pandas as pd
from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from ..config import Settings
from ..state import StateStore, merge_sorted
from .columns import FACT_COLUMNS
from .dates import build_dim_date

log = logging.getLogger(__name__)

# promo_key, promo_type, sale codes, description, is_promo
PROMOTIONS = [
    (0, "none", "(blank), L", "No promotion. L appears once in the raw data and is treated as a data-entry error.", False),
    (1, "bonus_buy", "B", "Bonus buy (community convention; not spelled out in the DFF manual).", True),
    (2, "price_reduction", "S", "Simple price reduction (community convention).", True),
    (3, "coupon", "C", "Coupon (community convention).", True),
    (4, "unknown_promo", "G", "Undocumented code whose price/volume pattern behaves like a promotion.", True),
]



def dim_promotion_pdf() -> pd.DataFrame:
    return pd.DataFrame(PROMOTIONS, columns=["promo_key", "promo_type", "sale_codes", "description", "is_promo"])


def build_fact(silver, promo_dim):
    keyed = silver.join(F.broadcast(promo_dim.select("promo_key", "promo_type")), "promo_type", "left")
    return keyed.select(
        F.date_format("week_start_date", "yyyyMMdd").cast("int").alias("date_key"),
        F.col("store_id").alias("store_key"),
        F.col("upc").alias("product_key"),
        F.coalesce("promo_key", F.lit(0)).alias("promo_key"),
        F.col("week").alias("week_id"),
        "units_sold", "bundle_qty", "bundle_price", "unit_price", "unit_cost",
        "gross_margin_pct", "revenue", "cost_of_goods", "gross_profit", "is_promo", "year",
    )


def build_dim_store(silver):
    return (silver.groupBy(F.col("store_id").alias("store_key"))
            .agg(F.min("week").alias("first_week_id"), F.max("week").alias("last_week_id"),
                 F.min("week_start_date").alias("first_active_date"),
                 F.max("week_start_date").alias("last_active_date"),
                 F.countDistinct("week").alias("weeks_active"),
                 F.countDistinct("upc").alias("products_carried"))
            .withColumn("store_name", F.concat(F.lit("DFF Store "), F.col("store_key").cast("string"))))


def run(spark: SparkSession, settings: Settings, store: StateStore, run_id: str) -> dict:
    t0 = time.perf_counter()
    state = store.load()
    years = state["pending_gold_years"]
    if not years and not state["dims_dirty"]:
        log.info("gold: nothing to rebuild")
        return {"years_rebuilt": [], "dims_rebuilt": False}

    silver = spark.read.parquet(settings.layer_path("silver", "sales"))
    promo = spark.createDataFrame(dim_promotion_pdf())
    out: dict = {}

    # ---- dimensions (small, full rebuild) ------------------------------
    products = spark.read.parquet(settings.layer_path("silver", "products"))
    dim_product = products.select(
        F.col("upc").alias("product_key"), "upc", "com_code", "descrip", "descrip_clean",
        "size_raw", "size_oz", "size_kind", "case_pack", "nitem", "manufacturer_code",
        "brand", "brand_source", "brand_confidence",
        "is_discontinued", "is_trial_size", "is_combo_store_only")
    # Inferred members: a UPC that appears in sales but not in the product
    # master still gets a dimension row, so the fact FK never breaks.
    orphans = (silver.select(F.col("upc").alias("product_key")).distinct()
               .join(dim_product.select("product_key"), "product_key", "left_anti"))
    inferred = orphans.select(
        "product_key", F.col("product_key").alias("upc"),
        *[F.lit(None).cast(dim_product.schema[c].dataType).alias(c)
          for c in dim_product.columns if c not in ("product_key", "upc", "brand", "brand_source", "brand_confidence")],
    ).withColumn("brand", F.lit("Unknown")).withColumn("brand_source", F.lit("inferred_member")) \
     .withColumn("brand_confidence", F.lit("low")).select(dim_product.columns)
    dim_product = dim_product.unionByName(inferred)
    dim_product.write.mode("overwrite").parquet(settings.layer_path("gold", "dim_product"))
    build_dim_store(silver).write.mode("overwrite").parquet(settings.layer_path("gold", "dim_store"))
    spark.createDataFrame(build_dim_date()).write.mode("overwrite").parquet(settings.layer_path("gold", "dim_date"))
    promo.write.mode("overwrite").parquet(settings.layer_path("gold", "dim_promotion"))
    out["dims_rebuilt"] = True

    # ---- fact (only changed year partitions) ---------------------------
    if years:
        fact = build_fact(silver.where(F.col("year").isin(years)), promo)
        fact.write.mode("overwrite").partitionBy("year").parquet(settings.layer_path("gold", "fact_sales"))
        out["fact_rows_written"] = (spark.read.parquet(settings.layer_path("gold", "fact_sales"))
                                    .where(F.col("year").isin(years)).count())
    out["years_rebuilt"] = years

    with store.transaction() as st:
        st["pending_load_years"] = merge_sorted(st["pending_load_years"], years)
        st["pending_gold_years"] = [y for y in st["pending_gold_years"] if y not in years]
        st["dims_dirty"] = False
        st["dims_pending_load"] = True
    out["seconds"] = round(time.perf_counter() - t0, 2)
    log.info("gold: rebuilt dims and fact years %s (%.1fs)", years, out["seconds"])
    return out
