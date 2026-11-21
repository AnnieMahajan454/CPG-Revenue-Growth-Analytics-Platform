"""Warehouse load tests against a real PostgreSQL.

Uses a separate database (``cpg_dw_test``, recreated per test) so the real
warehouse is never touched. Skipped automatically when no database is
reachable (e.g. on a laptop without Docker running).
"""
from __future__ import annotations

import os

import pytest

pytest.importorskip("pyspark")
psycopg2 = pytest.importorskip("psycopg2")

from pipeline.bronze import ingest  # noqa: E402
from pipeline.gold import build  # noqa: E402
from pipeline.silver import products, sales  # noqa: E402
from pipeline.state import StateStore  # noqa: E402
from pipeline.warehouse import load  # noqa: E402
from tests.pipeline.helpers import write_products, write_sales  # noqa: E402
from tests.pipeline.test_pipeline_spark import BATCH_1, BATCH_2  # noqa: E402

pytestmark = [pytest.mark.spark, pytest.mark.warehouse]
TEST_DB = "cpg_dw_test"


def _admin_conn():
    return psycopg2.connect(host=os.environ.get("POSTGRES_HOST", "localhost"),
                            port=int(os.environ.get("POSTGRES_PORT", "5432")),
                            dbname=os.environ.get("POSTGRES_DB", "cpg_dw"),
                            user=os.environ.get("POSTGRES_USER", "cpg"),
                            password=os.environ.get("POSTGRES_PASSWORD", ""))


@pytest.fixture
def test_db(monkeypatch):
    if not os.environ.get("POSTGRES_PASSWORD"):
        pytest.skip("POSTGRES_PASSWORD not set")
    try:
        conn = _admin_conn()
    except psycopg2.OperationalError as exc:
        pytest.skip(f"PostgreSQL not reachable: {exc}")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        cur.execute(f"CREATE DATABASE {TEST_DB}")
    conn.close()
    monkeypatch.setenv("POSTGRES_DB", TEST_DB)
    yield TEST_DB


def _pipeline_to_gold(spark, env, run_id):
    s = env["settings"]
    store = StateStore(s.state_dir)
    ingest.run(spark, s, store, run_id)
    products.run(spark, s, store, run_id)
    sales.run(spark, s, store, run_id)
    build.run(spark, s, store, run_id)
    return store


def _q(settings, sql, args=None):
    with load.connect(settings) as conn, conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def test_load_reconcile_and_integrity(spark, lake_env, test_db):
    write_products(lake_env["landing"])
    write_sales(lake_env["landing"], "wcer_b1.csv", BATCH_1)
    from pipeline.config import load_settings
    s = load_settings()  # re-read so POSTGRES_DB points at the test database
    lake_env["settings"] = s
    store = _pipeline_to_gold(spark, lake_env, "wh1")

    out = load.run(s, store, "wh1")
    assert out["years_loaded"] == [1989, 1990]
    assert out["fact_rows_loaded"] == 6
    assert all(r["match"] for r in out["reconciliation"])
    assert _q(s, "SELECT count(*) FROM dw.fact_sales")[0][0] == 6
    assert _q(s, "SELECT count(*) FROM dw.dim_date")[0][0] == 400
    # inferred member present, so the orphan UPC row satisfied the FK
    assert _q(s, "SELECT brand_source FROM dw.dim_product WHERE product_key = 9999999999")[0][0] == "inferred_member"
    # partitions exist per year
    parts = {r[0] for r in _q(s, "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                                 "WHERE i.inhparent = 'dw.fact_sales'::regclass")}
    assert parts == {"fact_sales_y1989", "fact_sales_y1990"}
    # marts populated
    assert _q(s, "SELECT count(*) FROM dw.mv_brand_month_sales")[0][0] > 0
    # audit tables populated
    assert _q(s, "SELECT count(*) FROM etl.load_audit")[0][0] == 2
    assert _q(s, "SELECT count(*) FROM etl.dq_results WHERE dataset = 'sales'")[0][0] > 0

    # the warehouse itself rejects a fact row with an unknown product (FK)
    with pytest.raises(psycopg2.errors.ForeignKeyViolation):
        _q(s, "INSERT INTO dw.fact_sales VALUES (19891116, 5, 123, 0, 10, 1, 1, 1, 1, 1, 10, 1, 1, 0, false)")
    # ...and a duplicate grain row (PK)
    with pytest.raises(psycopg2.errors.UniqueViolation):
        _q(s, "INSERT INTO dw.fact_sales SELECT * FROM dw.fact_sales LIMIT 1")


def test_incremental_reload_is_idempotent(spark, lake_env, test_db):
    from pipeline.config import load_settings
    s = load_settings()
    lake_env["settings"] = s
    write_products(lake_env["landing"])
    write_sales(lake_env["landing"], "wcer_b1.csv", BATCH_1)
    store = _pipeline_to_gold(spark, lake_env, "wh1")
    load.run(s, store, "wh1")
    before_1989 = _q(s, "SELECT count(*), sum(revenue) FROM dw.fact_sales_y1989")[0]

    # second delivery touches only 1990
    write_sales(lake_env["landing"], "wcer_b2.csv", BATCH_2)
    _pipeline_to_gold(spark, lake_env, "wh2")
    out = load.run(s, store, "wh2")
    assert out["years_loaded"] == [1990]
    assert _q(s, "SELECT count(*) FROM dw.fact_sales")[0][0] == 7
    assert _q(s, "SELECT units_sold FROM dw.fact_sales WHERE store_key=5 AND product_key=3800000110 AND week_id=20")[0][0] == 9
    assert _q(s, "SELECT count(*), sum(revenue) FROM dw.fact_sales_y1989")[0] == before_1989

    # forcing the same year to reload again changes nothing (idempotent)
    with store.transaction() as st:
        st["pending_load_years"] = [1990]
    load.run(s, store, "wh3")
    assert _q(s, "SELECT count(*) FROM dw.fact_sales")[0][0] == 7

    # nothing pending -> no fact work
    assert load.run(s, store, "wh4")["years_loaded"] == []
