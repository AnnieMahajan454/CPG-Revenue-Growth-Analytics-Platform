"""AWS Glue entry point for the pipeline's Spark stages.

The same Bronze/Silver/Gold code that runs locally runs on Glue: this file
only translates Glue job arguments into the environment variables the
pipeline already reads, and hands Glue's SparkSession to the stage functions.

Requires Glue 5.0 (Spark 3.5, Python 3.11) - the Silver layer uses
``array_compact``, which is not available in Glue 4.0 (Spark 3.3).

Job parameters (set on the Glue job, see aws/README.md):
    --STAGE          bronze | silver | gold
    --LAKE_ROOT      s3://<bucket>/lake          (s3:// is converted to s3a://)
    --LANDING_DIR    s3://<bucket>/landing
    --DQ_REPORTS_DIR s3://<bucket>/reports/data_quality
    --extra-py-files s3://<bucket>/artifacts/cpg_pipeline.zip
    --additional-python-modules  s3fs,PyYAML
"""
from __future__ import annotations

import os
import sys

from awsglue.context import GlueContext  # type: ignore[import-not-found]
from awsglue.job import Job  # type: ignore[import-not-found]
from awsglue.utils import getResolvedOptions  # type: ignore[import-not-found]
from pyspark.context import SparkContext

ARGS = getResolvedOptions(sys.argv, ["JOB_NAME", "STAGE", "LAKE_ROOT", "LANDING_DIR", "DQ_REPORTS_DIR"])


def _s3a(uri: str) -> str:
    return "s3a://" + uri[len("s3://"):] if uri.startswith("s3://") else uri


os.environ["LAKE_ROOT"] = _s3a(ARGS["LAKE_ROOT"])
os.environ["LANDING_DIR"] = _s3a(ARGS["LANDING_DIR"])
os.environ["DQ_REPORTS_DIR"] = _s3a(ARGS["DQ_REPORTS_DIR"])
os.environ.setdefault("LOG_DIR", "/tmp/logs")

# Imported after the environment is set so config resolves to S3 paths.
from pipeline.config import load_settings  # noqa: E402
from pipeline.logging_config import setup_logging  # noqa: E402
from pipeline.run import STAGES, run_stage  # noqa: E402
from pipeline.state import StateStore  # noqa: E402

sc = SparkContext.getOrCreate()
glue = GlueContext(sc)
spark = glue.spark_session
spark.conf.set("spark.sql.sources.partitionOverwriteMode", "dynamic")
job = Job(glue)
job.init(ARGS["JOB_NAME"], ARGS)

run_id = f"glue__{ARGS['JOB_NAME']}__{os.environ.get('JOB_RUN_ID', 'manual')}"
setup_logging(run_id)
settings = load_settings()
stage = ARGS["STAGE"]
if stage not in ("bronze", "silver", "gold", "dq-gate"):
    raise ValueError(f"unsupported Glue stage {stage!r}; the warehouse load runs outside Glue")
run_stage(stage, settings, StateStore(settings.state_dir), run_id, spark)
job.commit()
