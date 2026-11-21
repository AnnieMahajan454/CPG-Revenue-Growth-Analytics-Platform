"""Integration tests: Bronze -> Silver -> Gold on small fixtures (local Spark).

Fixture rows use the real Dominick's column layout and real product UPCs.
Weeks 10 and 20 fall in 1989 and 1990, so partition-level incremental
behaviour can be checked.
"""
from __future__ import annotations

import shutil

import pytest

pytest.importorskip("pyspark")

import pyarrow.csv as pacsv
import pyarrow.parquet as pq
from pyspark.sql import functions as F

from pipeline.bronze import ingest
from pipeline.gold import build
from pipeline.quality.report import DataQualityError, read_latest
from pipeline.run import stage_dq_gate
from pipeline.silver import products, sales
from pipeline.state import StateStore

from tests.pipeline.helpers import write_products, write_sales

pytestmark = pytest.mark.spark

BATCH_1 = [
    "5,3800000110,10,12,1,2.49,,22.5,1,,",      # valid
    "5,3800000110,20,8,1,2.29,B,18.0,1,,",      # valid, promo (1990)
    "8,3800000000,10,0,1,0,,0,1,,",             # PRICE=0 -> reject
    "8,3800000101,10,5,1,2.99,,25,0,,",         # OK=0 -> reject
    "8,3000002390,10,3,1,3.19,,120,1,,",        # PROFIT>99 -> reject
    "9,3000002390,10,abc,1,3.19,,20,1,,",       # MOVE not numeric -> cast error
    "9,3000002390,20,4,2,5.00,S,15,1,,",        # valid bundle: unit price 2.50
    "5,3800000110,10,12,1,2.49,,22.5,1,,",      # exact duplicate of row 1
    "9,9999999999,20,1,1,1.00,,10,1,,",         # UPC not in product master (orphan)
    "9,3800000110,20,2,1,2.50,G,10,1,,",        # valid, undocumented promo code G
    "10,3800000110,10,6,1,2.49,,22.5,1,,",      # valid
]
BATCH_2 = [
    "5,3800000110,20,9,1,2.29,B,18.0,1,,",      # correction of an existing key (8 -> 9 units)
    "5,3800000110,30,7,1,2.49,,22,1,,",         # new key, also 1990
]


def _run_to_silver(spark, env, run_id="test-run"):
    s = env["settings"]
    store = StateStore(s.state_dir)
    ingest.run(spark, s, store, run_id)
    products.run(spark, s, store, run_id)
    res = sales.run(spark, s, store, run_id)
    return store, res


def test_bronze_preserves_raw_and_is_idempotent(spark, lake_env):
    s = lake_env["settings"]
    write_products(lake_env["landing"])
    f = write_sales(lake_env["landing"], "wcer_b1.csv", BATCH_1)
    store = StateStore(s.state_dir)

    first = ingest.run(spark, s, store, "r1")
    assert first["new_batches"] == 2
    bronze = spark.read.parquet(s.layer_path("bronze", "sales"))
    assert bronze.count() == len(BATCH_1)
    # raw values are preserved as text, including the invalid one
    assert bronze.where(F.col("MOVE") == "abc").count() == 1
    assert {"_batch_id", "_ingested_at", "_source_file", "_file_sha256", "_ingest_seq"} <= set(bronze.columns)

    # same file again, and the same content under a new name: both skipped
    shutil.copyfile(f, lake_env["landing"] / "wcer_copy.csv")
    again = ingest.run(spark, s, store, "r2")
    assert again["new_batches"] == 0
    assert spark.read.parquet(s.layer_path("bronze", "sales")).count() == len(BATCH_1)


def test_bronze_reads_parquet(spark, lake_env):
    s = lake_env["settings"]
    write_products(lake_env["landing"])
    csv_path = write_sales(lake_env["landing"], "tmp.csv", BATCH_1[:3])
    table = pacsv.read_csv(csv_path, convert_options=pacsv.ConvertOptions(
        column_types={c: "string" for c in ["STORE", "UPC", "WEEK", "MOVE", "QTY", "PRICE", "SALE",
                                            "PROFIT", "OK", "PRICE_HEX", "PROFIT_HEX"]}))
    pq.write_table(table, lake_env["landing"] / "wcer_part.parquet")
    csv_path.unlink()
    res = ingest.run(spark, s, StateStore(s.state_dir), "r1")
    fmts = {r["_source_format"] for r in spark.read.parquet(s.layer_path("bronze", "sales")).select("_source_format").distinct().collect()}
    assert res["details"]["sales"][0]["rows"] == 3 and fmts == {"parquet"}


def test_bronze_rejects_file_missing_columns(spark, lake_env):
    s = lake_env["settings"]
    (lake_env["landing"] / "wcer_bad.csv").write_text("STORE,UPC\n1,2\n")
    with pytest.raises(ingest.SchemaMismatchError):
        ingest.run(spark, s, StateStore(s.state_dir), "r1")


def test_silver_cleans_quarantines_and_reports(spark, lake_env):
    write_products(lake_env["landing"])
    write_sales(lake_env["landing"], "wcer_b1.csv", BATCH_1)
    store, res = _run_to_silver(spark, lake_env)
    s = lake_env["settings"]

    assert res["rows_in"] == 11 and res["rows_rejected"] == 4
    silver = spark.read.parquet(s.layer_path("silver", "sales"))
    assert silver.count() == 6
    assert silver.groupBy("upc", "store_id", "week").count().where("count > 1").count() == 0

    bundle = silver.where("store_id = 9 AND upc = 3000002390").first()
    assert bundle.unit_price == pytest.approx(2.5)
    assert bundle.revenue == pytest.approx(10.0)
    assert bundle.unit_cost == pytest.approx(2.5 * 0.85)
    assert bundle.promo_type == "price_reduction" and bundle.is_promo
    assert silver.where("sale_code_raw = 'G'").first().promo_type == "unknown_promo"
    assert str(silver.where("week = 10").first().week_start_date) == "1989-11-16"

    q = spark.read.parquet(s.layer_path("silver", "sales_quarantine"))
    reasons = {r.primary_reason for r in q.select("primary_reason").collect()}
    assert reasons == {"price_not_positive", "ok_flag_not_1", "profit_out_of_range",
                       "cast_error:MOVE", "duplicate_in_batch"}
    assert q.where("raw_MOVE = 'abc'").count() == 1  # raw value kept for forensics

    rep = read_latest(s.reports_dir, "sales")
    assert rep["status"] == "passed_with_warnings"          # orphan UPC is a warning
    assert rep["failed_warning_checks"] == ["orphan_products"]
    assert rep["metrics"]["duplicates_in_batch"] == 1
    assert store.load()["pending_gold_years"] == [1989, 1990]
    stage_dq_gate(s, store, "test-run")  # does not raise


def test_incremental_upsert_touches_only_changed_year(spark, lake_env):
    s = lake_env["settings"]
    write_products(lake_env["landing"])
    write_sales(lake_env["landing"], "wcer_b1.csv", BATCH_1)
    store, _ = _run_to_silver(spark, lake_env, "run1")
    build.run(spark, s, store, "run1")
    assert store.load()["pending_gold_years"] == []

    silver_1989 = sorted(p.name for p in (lake_env["lake"] / "silver" / "sales" / "year=1989").iterdir())

    write_sales(lake_env["landing"], "wcer_b2.csv", BATCH_2)
    _, res = _run_to_silver(spark, lake_env, "run2")
    assert res["rows_in"] == 2 and res["years_touched"] == [1990]

    silver = spark.read.parquet(s.layer_path("silver", "sales"))
    assert silver.count() == 7  # 6 + 1 new key; the correction replaced a row
    corrected = silver.where("store_id = 5 AND upc = 3800000110 AND week = 20").collect()
    assert len(corrected) == 1 and corrected[0].units_sold == 9
    # the 1989 partition was not rewritten
    assert sorted(p.name for p in (lake_env["lake"] / "silver" / "sales" / "year=1989").iterdir()) == silver_1989
    assert read_latest(s.reports_dir, "sales")["metrics"]["rows_superseded"] == 1
    assert store.load()["pending_gold_years"] == [1990]

    # no new data -> nothing happens
    assert sales.run(spark, s, store, "run3") == {"new_batches": 0}


def test_gold_star_schema(spark, lake_env):
    s = lake_env["settings"]
    write_products(lake_env["landing"])
    write_sales(lake_env["landing"], "wcer_b1.csv", BATCH_1)
    store, _ = _run_to_silver(spark, lake_env)
    out = build.run(spark, s, store, "test-run")
    assert out["years_rebuilt"] == [1989, 1990] and out["fact_rows_written"] == 6

    g = {t: spark.read.parquet(s.layer_path("gold", t))
         for t in ("fact_sales", "dim_product", "dim_store", "dim_date", "dim_promotion")}
    fact = g["fact_sales"]
    # every fact key resolves to a dimension row (referential integrity)
    for dim, key in (("dim_product", "product_key"), ("dim_store", "store_key"),
                     ("dim_date", "date_key"), ("dim_promotion", "promo_key")):
        assert fact.join(g[dim], key, "left_anti").count() == 0, dim
    assert g["dim_date"].count() == 400
    assert g["dim_promotion"].count() == 5
    inferred = g["dim_product"].where("product_key = 9999999999").first()
    assert inferred.brand_source == "inferred_member"
    assert g["dim_product"].where("product_key = 3800000000").first().brand == "Kellogg's"
    assert fact.where("is_promo").count() == 3
    assert fact.agg(F.sum("revenue")).first()[0] == pytest.approx(
        12 * 2.49 + 8 * 2.29 + 10.0 + 1.0 + 2 * 2.50 + 6 * 2.49)
    st = store.load()
    assert st["pending_load_years"] == [1989, 1990] and st["dims_pending_load"]


def test_failed_quality_check_blocks_publish(spark, lake_env):
    s = lake_env["settings"]
    write_products(lake_env["landing"])
    # every row invalid -> reject rate 100% > 40% threshold
    write_sales(lake_env["landing"], "wcer_bad.csv", ["1,3800000110,5,0,1,0,,0,1,,",
                                                       "1,3800000110,6,3,1,2.0,,20,0,,"])
    store, res = _run_to_silver(spark, lake_env)
    assert res["dq_status"] == "failed"
    assert not (lake_env["lake"] / "silver" / "sales").exists()   # nothing published
    assert store.load()["silver_processed"].get("sales", []) == []  # batch will be retried
    assert (lake_env["lake"] / "silver" / "sales_quarantine").exists()
    with pytest.raises(DataQualityError):
        stage_dq_gate(s, store, "test-run")
