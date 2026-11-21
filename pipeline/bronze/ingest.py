"""Bronze layer: raw batch ingestion.

Every new file in the landing zone becomes one Bronze *batch*:

* All source columns are kept, stored as strings exactly as they appeared in
  the file (no casting, no filtering), so Bronze is a faithful, replayable
  copy of what the source sent. Type problems are detected later in Silver.
* Lineage columns are added: ``_batch_id``, ``_source_file``,
  ``_source_format``, ``_file_sha256``, ``_ingested_at``, ``_ingest_seq``.
* Data is written as Parquet partitioned by ``_batch_id``.

Duplicate processing is prevented with a content-hash manifest: a file whose
SHA-256 is already recorded is skipped, even under a different name. The batch
id is derived from the hash, so retrying a failed ingestion overwrites the same
partition instead of creating a second copy (idempotent retries).
"""
from __future__ import annotations

import logging
import time

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from ..config import Settings
from ..state import StateStore, file_sha256, utc_now
from .discovery import SOURCE_COLUMNS, discover_files, pending_files  # noqa: F401

log = logging.getLogger(__name__)

class SchemaMismatchError(ValueError):
    pass


def read_source(spark: SparkSession, path: str, dataset: str, settings: Settings) -> DataFrame:
    """Read a CSV or Parquet source file with every column as a string."""
    if path.lower().endswith(".parquet"):
        df = spark.read.parquet(path)
        df = df.select([F.col(c).cast("string").alias(c) for c in df.columns])
        fmt = "parquet"
    else:
        df = (
            spark.read.option("header", True)
            .option("inferSchema", False)          # keep raw text; Silver casts
            .option("encoding", settings.sources[dataset].get("encoding", "UTF-8"))
            .option("mode", "PERMISSIVE")
            .csv(path)
        )
        fmt = "csv"

    # Normalise header whitespace / case so " Store" and "store" both match.
    df = df.toDF(*[c.strip().upper() for c in df.columns])
    spec = SOURCE_COLUMNS[dataset]
    missing = [c for c in spec["required"] if c not in df.columns]
    if missing:
        raise SchemaMismatchError(f"{path}: missing required columns {missing}")
    for c in spec["optional"]:
        if c not in df.columns:
            df = df.withColumn(c, F.lit(None).cast("string"))
    extra = [c for c in df.columns if c not in spec["required"] + spec["optional"]]
    if extra:
        log.warning("%s: ignoring unexpected columns %s", path, extra)
    return df.select(spec["required"] + spec["optional"]).withColumn("_source_format", F.lit(fmt))


def ingest_dataset(spark: SparkSession, settings: Settings, store: StateStore,
                   dataset: str, run_id: str) -> list[dict]:
    target = settings.layer_path("bronze", dataset)
    results: list[dict] = []

    for path in discover_files(settings, dataset):
        sha = file_sha256(path)
        state = store.load()
        if sha in state["files"]:
            log.info("skip %s: already ingested as batch %s", path, state["files"][sha]["batch_id"])
            continue

        batch_id = sha[:16]
        ingested_at = utc_now()
        # Monotonic sequence: defines "latest wins" when the same key arrives twice.
        seq = 1 + max((f.get("seq", 0) for f in state["files"].values()), default=0)
        t0 = time.perf_counter()
        df = (
            read_source(spark, path, dataset, settings)
            .withColumn("_source_file", F.lit(path.replace("\\", "/").split("/")[-1]))
            .withColumn("_file_sha256", F.lit(sha))
            .withColumn("_ingested_at", F.to_timestamp(F.lit(ingested_at)))
            .withColumn("_ingest_seq", F.lit(seq).cast("int"))
            .withColumn("_batch_id", F.lit(batch_id))
        )
        # Dynamic partition overwrite: replaces only this batch's partition.
        df.write.mode("overwrite").partitionBy("_batch_id").parquet(target)

        rows = spark.read.parquet(target).where(F.col("_batch_id") == batch_id).count()
        elapsed = round(time.perf_counter() - t0, 2)

        with store.transaction() as st:
            st["files"][sha] = {
                "dataset": dataset, "path": path, "batch_id": batch_id,
                "rows": rows, "ingested_at": ingested_at, "run_id": run_id, "seq": seq,
            }
            batches = st["bronze_batches"].setdefault(dataset, [])
            if batch_id not in batches:
                batches.append(batch_id)
            if dataset == "products":
                st["dims_dirty"] = True

        log.info("bronze %s: ingested %s -> batch %s (%s rows, %.2fs)",
                 dataset, path, batch_id, f"{rows:,}", elapsed)
        results.append({"dataset": dataset, "file": path, "batch_id": batch_id,
                        "rows": rows, "seconds": elapsed})
    if not results:
        log.info("bronze %s: no new files in %s", dataset, settings.landing_dir)
    return results


def run(spark: SparkSession, settings: Settings, store: StateStore, run_id: str) -> dict:
    out = {"products": ingest_dataset(spark, settings, store, "products", run_id),
           "sales": ingest_dataset(spark, settings, store, "sales", run_id)}
    return {"new_batches": sum(len(v) for v in out.values()),
            "rows_ingested": sum(r["rows"] for v in out.values() for r in v),
            "details": out}
