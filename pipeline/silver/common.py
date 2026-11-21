"""Helpers shared by the Silver transformations."""
from __future__ import annotations

from pyspark.sql import Column, DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from ..quality.rules import RecordRule


def latest_first() -> list[Column]:
    """Ordering for "latest version of a key wins": highest ingestion sequence first.
    (A function, not a constant: Column objects need an active SparkContext.)"""
    return [F.col("_ingest_seq").desc(), F.col("_batch_id").desc()]


def cast_with_flag(raw: str, target: str, dtype: str) -> tuple[Column, Column]:
    """Cast a raw string column; return (typed column, cast-failed flag).

    A cast failure is a non-blank input that becomes NULL after casting
    (e.g. 'abc' -> int). Blank input is a NULL, not a cast failure.
    """
    trimmed = F.trim(F.col(raw))
    blank = trimmed.isNull() | (trimmed == "")
    typed = F.when(blank, F.lit(None)).otherwise(trimmed).cast(dtype).alias(target)
    failed = (~blank) & trimmed.cast(dtype).isNull()
    return typed, failed


def add_reject_reasons(df: DataFrame, rules: list[RecordRule],
                       cast_flags: dict[str, Column]) -> DataFrame:
    """Add `reject_reasons` (array<string>) and one boolean column per warn rule."""
    reasons = [F.when(flag, F.lit(f"cast_error:{col}")) for col, flag in cast_flags.items()]
    reasons += [F.when(~F.expr(r.pass_expr), F.lit(r.reason)) for r in rules if r.is_reject]
    out = df.withColumn("reject_reasons", F.array_compact(F.array(*reasons)))
    for r in rules:
        if not r.is_reject:
            out = out.withColumn(f"_warn_{r.name}", ~F.expr(r.pass_expr))
    return out


def violation_metrics(df: DataFrame, rules: list[RecordRule], null_cols: list[str]) -> dict:
    """One aggregation pass: violation count per rule + null count per column."""
    aggs = [F.count(F.lit(1)).alias("__rows")]
    aggs += [F.sum(F.when(~F.expr(r.pass_expr), 1).otherwise(0)).alias(f"rule__{r.name}") for r in rules]
    aggs += [F.sum(F.when(F.col(c).isNull(), 1).otherwise(0)).alias(f"null__{c}") for c in null_cols]
    row = df.agg(*aggs).collect()[0].asDict()
    violations = {r.name: {"severity": r.severity, "reason": r.reason,
                           "count": int(row[f"rule__{r.name}"] or 0)} for r in rules}
    nulls = {c: int(row[f"null__{c}"] or 0) for c in null_cols}
    return {"rows": int(row["__rows"]), "violations": violations, "nulls": nulls}


def reason_counts(rejected: DataFrame) -> dict:
    rows = (rejected.select(F.explode("reject_reasons").alias("r"))
            .groupBy("r").count().collect())
    return {r["r"]: int(r["count"]) for r in rows}


def dedupe_latest(df: DataFrame, key: list[str]) -> tuple[DataFrame, DataFrame]:
    """Split into (latest row per key, older duplicates)."""
    w = Window.partitionBy(*key).orderBy(*latest_first())
    ranked = df.withColumn("_rn", F.row_number().over(w))
    return (ranked.where("_rn = 1").drop("_rn"),
            ranked.where("_rn > 1").drop("_rn"))


def path_exists(spark: SparkSession, path: str) -> bool:
    jvm = spark._jvm
    hpath = jvm.org.apache.hadoop.fs.Path(path)
    fs = hpath.getFileSystem(spark._jsc.hadoopConfiguration())
    return fs.exists(hpath)


def delete_path(spark: SparkSession, path: str) -> None:
    jvm = spark._jvm
    hpath = jvm.org.apache.hadoop.fs.Path(path)
    fs = hpath.getFileSystem(spark._jsc.hadoopConfiguration())
    if fs.exists(hpath):
        fs.delete(hpath, True)
