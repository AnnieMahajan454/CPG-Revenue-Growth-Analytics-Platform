"""Fixtures for pipeline tests.

Spark tests use a tiny local SparkSession and an isolated temporary lake /
landing zone per test, built from small hand-written CSV fixtures that use
the exact Dominick's file layout.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from pipeline.config import load_settings

from tests.pipeline.helpers import PRODUCTS_CSV, SALES_HEADER, write_products, write_sales  # noqa: F401


def _spark_available() -> bool:
    if shutil.which("java") is None and not os.environ.get("JAVA_HOME"):
        return False
    # Spark writes need winutils on native Windows; run these tests in Docker there.
    if sys.platform.startswith("win") and not os.environ.get("HADOOP_HOME"):
        return False
    try:
        import pyspark  # noqa: F401
    except ImportError:
        return False
    return True


def pytest_collection_modifyitems(config, items):
    skip_spark = pytest.mark.skip(reason="Spark/Java not available here (run: docker compose run --rm pipeline pytest)")
    ok = _spark_available()
    for item in items:
        if "spark" in item.keywords and not ok:
            item.add_marker(skip_spark)


@pytest.fixture
def lake_env(tmp_path, monkeypatch):
    """Point the pipeline at a fresh temporary lake, landing and reports dir."""
    lake, landing, reports = tmp_path / "lake", tmp_path / "landing", tmp_path / "reports"
    landing.mkdir()
    monkeypatch.setenv("LAKE_ROOT", str(lake))
    monkeypatch.setenv("LANDING_DIR", str(landing))
    monkeypatch.setenv("DQ_REPORTS_DIR", str(reports))
    monkeypatch.setenv("SPARK_SHUFFLE_PARTITIONS", "2")
    monkeypatch.setenv("SPARK_DRIVER_MEMORY", "1g")
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    return {"lake": lake, "landing": landing, "reports": reports, "settings": load_settings()}


@pytest.fixture(scope="session")
def spark():
    from pyspark.sql import SparkSession
    s = (SparkSession.builder.master("local[2]").appName("pipeline-tests")
         .config("spark.sql.shuffle.partitions", "2")
         .config("spark.sql.sources.partitionOverwriteMode", "dynamic")
         .config("spark.sql.session.timeZone", "UTC")
         .config("spark.sql.execution.arrow.pyspark.enabled", "true")
         .config("spark.ui.enabled", "false")
         .getOrCreate())
    s.sparkContext.setLogLevel("ERROR")
    yield s
    s.stop()
