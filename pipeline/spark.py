"""SparkSession factory.

Local mode by default. When the lake lives on S3 the s3a connector is
configured; credentials are taken from the standard AWS provider chain
(env vars, ~/.aws, or an IAM role) - never from this code.
"""
from __future__ import annotations

from pyspark.sql import SparkSession

from .config import Settings

# hadoop-aws must match the Hadoop version bundled with PySpark 3.5 (3.3.4).
_HADOOP_AWS = "org.apache.hadoop:hadoop-aws:3.3.4"


def get_spark(settings: Settings) -> SparkSession:
    cfg = settings.spark
    builder = (
        SparkSession.builder.appName(cfg["app_name"])
        .master(cfg["master"])
        .config("spark.driver.memory", cfg["driver_memory"])
        .config("spark.sql.shuffle.partitions", str(cfg["shuffle_partitions"]))
        # Overwrite only the partitions present in the DataFrame being written;
        # this is what makes partition-level incremental rewrites safe.
        .config("spark.sql.sources.partitionOverwriteMode", "dynamic")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.parquet.compression.codec", "snappy")
        .config("spark.ui.showConsoleProgress", "false")
        # Arrow makes pandas<->Spark conversion fast and maps NaN to NULL.
        .config("spark.sql.execution.arrow.pyspark.enabled", "true")
    )

    if settings.lake_root.startswith("s3a://"):
        builder = builder.config("spark.jars.packages", _HADOOP_AWS).config(
            "spark.hadoop.fs.s3a.aws.credentials.provider",
            "com.amazonaws.auth.DefaultAWSCredentialsProviderChain",
        )
        endpoint = settings.aws.get("s3_endpoint")
        if endpoint:  # S3-compatible store such as MinIO
            builder = builder.config("spark.hadoop.fs.s3a.endpoint", endpoint).config(
                "spark.hadoop.fs.s3a.path.style.access", "true"
            )

    spark = builder.getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    return spark
