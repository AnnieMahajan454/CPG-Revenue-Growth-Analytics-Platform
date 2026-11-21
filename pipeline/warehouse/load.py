"""Load the Gold star schema into PostgreSQL.

* DDL in ``sql/warehouse`` is applied idempotently on every run.
* Dimensions: COPY into a temp table, then ``INSERT ... ON CONFLICT DO UPDATE``
  (upsert, Type 1).
* Fact: one partition per year. For every year Gold marked as changed, the
  loader bulk-loads a replacement partition with COPY and swaps it in
  (DETACH old / ATTACH new) inside a single transaction - idempotent
  (re-running gives the same result) and never leaves a half-loaded year
  visible to readers. See ``load_fact_year`` for the two strategies.
* After loading, row counts and revenue totals per year are reconciled
  against the Gold Parquet files; a mismatch fails the stage.

Parquet is streamed to COPY in record batches with pyarrow, so memory stays
flat regardless of table size.
"""
from __future__ import annotations

import io
import json
import logging
import time
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import fsspec
import psycopg2
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.dataset as ds

from ..config import PROJECT_ROOT, Settings
from ..gold.columns import FACT_COLUMNS
from ..quality.report import read_latest
from ..state import StateStore, to_fsspec_uri

log = logging.getLogger(__name__)

SQL_DIR = PROJECT_ROOT / "sql" / "warehouse"

DIMENSIONS = {
    "dim_date": "date_key",
    "dim_promotion": "promo_key",
    "dim_product": "product_key",
    "dim_store": "store_key",
}
FACT_LOAD_COLUMNS = [c for c in FACT_COLUMNS if c != "year"]


class ReconciliationError(RuntimeError):
    pass


@contextmanager
def connect(settings: Settings):
    w = settings.warehouse
    if not w.get("password"):
        raise RuntimeError("POSTGRES_PASSWORD is not set (see .env.example)")
    conn = psycopg2.connect(host=w["host"], port=int(w["port"]), dbname=w["database"],
                            user=w["user"], password=w["password"])
    try:
        yield conn
    finally:
        conn.close()


def apply_ddl(conn) -> None:
    with conn, conn.cursor() as cur:
        for f in sorted(SQL_DIR.glob("*.sql")):
            cur.execute(f.read_text(encoding="utf-8"))
    log.info("warehouse DDL applied (%s)", ", ".join(p.name for p in sorted(SQL_DIR.glob('*.sql'))))


def ensure_partition(cur, year: int) -> str:
    name = f"fact_sales_y{year}"
    cur.execute(
        f"CREATE TABLE IF NOT EXISTS dw.{name} PARTITION OF dw.fact_sales "
        f"FOR VALUES FROM ({year}0101) TO ({year + 1}0101)"
    )
    return name


def _dataset(path: str):
    uri = to_fsspec_uri(path)
    if "://" in uri:
        fs, p = fsspec.core.url_to_fs(uri)
        return ds.dataset(p, format="parquet", partitioning="hive", filesystem=fs)
    return ds.dataset(path, format="parquet", partitioning="hive")


def _copy_batches(cur, table: str, columns: list[str], batches) -> int:
    """Stream Arrow record batches into COPY ... FROM STDIN (CSV)."""
    total = 0
    sql = f"COPY {table} ({', '.join(columns)}) FROM STDIN WITH (FORMAT csv, HEADER false)"
    for batch in batches:
        if batch.num_rows == 0:
            continue
        buf = io.BytesIO()
        pacsv.write_csv(pa.Table.from_batches([batch]).select(columns), buf,
                        write_options=pacsv.WriteOptions(include_header=False))
        buf.seek(0)
        cur.copy_expert(sql, buf)
        total += batch.num_rows
    return total


def load_dimensions(conn, settings: Settings) -> dict:
    counts = {}
    with conn, conn.cursor() as cur:
        for table, key in DIMENSIONS.items():
            dset = _dataset(settings.layer_path("gold", table))
            cols = dset.schema.names
            cur.execute(f"CREATE TEMP TABLE stg_{table} (LIKE dw.{table} INCLUDING DEFAULTS) ON COMMIT DROP")
            n = _copy_batches(cur, f"stg_{table}", cols, dset.to_batches())
            updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c != key)
            if table in ("dim_product", "dim_store"):
                updates += ", updated_at = now()"
            cur.execute(
                f"INSERT INTO dw.{table} ({', '.join(cols)}) "
                f"SELECT {', '.join(cols)} FROM stg_{table} "
                f"ON CONFLICT ({key}) DO UPDATE SET {updates}"
            )
            counts[table] = n
    log.info("dimensions upserted: %s", counts)
    return counts


def _partition_exists(cur, name: str) -> bool:
    cur.execute("SELECT 1 FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                "WHERE i.inhparent = 'dw.fact_sales'::regclass AND c.relname = %s", (name,))
    return cur.fetchone() is not None


def load_fact_year(conn, settings: Settings, year: int, batch_rows: int,
                   strategy: str = "swap") -> dict:
    """Reload one year partition, atomically, in a single transaction.

    strategy="truncate": TRUNCATE the live partition and COPY into it. Every
        row maintains 4 indexes and fires 4 foreign-key checks as it arrives.
    strategy="swap" (default): COPY into a bare staging table (no indexes, no
        FKs), build the PK/indexes once in bulk, then DETACH the old partition
        and ATTACH the new one. ATTACH validates the foreign keys with one
        set-based query, and the pre-added range CHECK lets PostgreSQL skip
        re-scanning for the partition bound. Both are idempotent; readers see
        either the old or the new year, never a partial one.
    """
    t0 = time.perf_counter()
    dset = _dataset(settings.layer_path("gold", "fact_sales"))
    batches = dset.to_batches(filter=ds.field("year") == year, columns=FACT_LOAD_COLUMNS,
                              batch_size=batch_rows)
    part = f"fact_sales_y{year}"
    lo, hi = year * 10000 + 101, (year + 1) * 10000 + 101
    with conn, conn.cursor() as cur:  # one transaction per year
        if strategy == "truncate":
            ensure_partition(cur, year)
            cur.execute(f"TRUNCATE dw.{part}")
            n = _copy_batches(cur, f"dw.{part}", FACT_LOAD_COLUMNS, batches)
        elif strategy == "swap":
            new = f"{part}_load"
            cur.execute(f"DROP TABLE IF EXISTS dw.{new}")
            cur.execute(f"CREATE TABLE dw.{new} (LIKE dw.fact_sales INCLUDING DEFAULTS INCLUDING CONSTRAINTS)")
            n = _copy_batches(cur, f"dw.{new}", FACT_LOAD_COLUMNS, batches)
            cur.execute(f"ALTER TABLE dw.{new} ADD CONSTRAINT {new}_bound "
                        f"CHECK (date_key >= {lo} AND date_key < {hi})")
            # Same definitions as the parent's indexes, so ATTACH adopts them
            # instead of building new ones.
            cur.execute(f"ALTER TABLE dw.{new} ADD PRIMARY KEY (date_key, store_key, product_key)")
            cur.execute(f"CREATE INDEX ON dw.{new} (product_key, date_key)")
            cur.execute(f"CREATE INDEX ON dw.{new} (store_key, date_key)")
            cur.execute(f"CREATE INDEX ON dw.{new} (promo_key, date_key) WHERE promo_key <> 0")
            if _partition_exists(cur, part):
                cur.execute(f"ALTER TABLE dw.fact_sales DETACH PARTITION dw.{part}")
                cur.execute(f"DROP TABLE dw.{part}")
            cur.execute(f"ALTER TABLE dw.fact_sales ATTACH PARTITION dw.{new} FOR VALUES FROM ({lo}) TO ({hi})")
            cur.execute(f"ALTER TABLE dw.{new} DROP CONSTRAINT {new}_bound")
            cur.execute(f"ALTER TABLE dw.{new} RENAME TO {part}")
        else:
            raise ValueError(f"unknown load strategy {strategy!r}")
        cur.execute(f"ANALYZE dw.{part}")
    secs = round(time.perf_counter() - t0, 2)
    log.info("fact year %s: %s rows loaded into dw.%s via %s (%.1fs)", year, f"{n:,}", part, strategy, secs)
    return {"year": year, "rows": n, "seconds": secs, "strategy": strategy}


def reconcile(conn, settings: Settings, years: list[int]) -> list[dict]:
    """Compare row count and revenue per year: Gold Parquet vs PostgreSQL."""
    dset = _dataset(settings.layer_path("gold", "fact_sales"))
    out = []
    with conn.cursor() as cur:
        for y in years:
            t = dset.to_table(filter=ds.field("year") == y, columns=["revenue"])
            lake_rows = t.num_rows
            lake_rev = round(pc.sum(t["revenue"]).as_py() or 0.0, 2)
            cur.execute("SELECT COUNT(*), COALESCE(SUM(revenue), 0) FROM dw.fact_sales "
                        "WHERE date_key >= %s AND date_key < %s", (y * 10000 + 101, (y + 1) * 10000 + 101))
            dw_rows, dw_rev = cur.fetchone()
            dw_rev = float(round(Decimal(dw_rev), 2))
            ok = lake_rows == dw_rows and abs(lake_rev - dw_rev) <= max(0.01, abs(lake_rev) * 1e-9)
            out.append({"year": y, "lake_rows": lake_rows, "dw_rows": dw_rows,
                        "lake_revenue": lake_rev, "dw_revenue": dw_rev, "match": ok})
    bad = [r for r in out if not r["match"]]
    if bad:
        raise ReconciliationError(f"lake vs warehouse mismatch: {bad}")
    log.info("reconciliation passed for years %s", years)
    return out


def refresh_marts(conn) -> None:
    with conn, conn.cursor() as cur:
        cur.execute("SELECT matviewname, ispopulated FROM pg_matviews WHERE schemaname = 'dw'")
        for name, populated in cur.fetchall():
            # CONCURRENTLY keeps the view readable during refresh; it needs a
            # unique index and an already-populated view.
            mode = "CONCURRENTLY " if populated else ""
            cur.execute(f"REFRESH MATERIALIZED VIEW {mode}dw.{name}")
    log.info("materialized views refreshed")


def record_dq_results(conn, settings: Settings) -> None:
    rows = []
    for dataset in ("products", "sales"):
        rep = read_latest(settings.reports_dir, dataset)
        if not rep:
            continue
        for name, v in rep["rule_violations"].items():
            rows.append((rep["run_id"], dataset, name, "record_rule", v["severity"],
                         v["count"] == 0, str(v["count"]), "0"))
        for c in rep["dataset_checks"]:
            rows.append((rep["run_id"], dataset, c["name"], "dataset_check", c["severity"],
                         c["passed"], json.dumps(c["observed"]), json.dumps(c["threshold"])))
    with conn, conn.cursor() as cur:
        for r in rows:
            cur.execute(
                "INSERT INTO etl.dq_results (run_id, dataset, check_name, check_kind, severity, passed, observed, threshold) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id, dataset, check_name) DO UPDATE "
                "SET passed = EXCLUDED.passed, observed = EXCLUDED.observed, recorded_at = now()", r)


def record_run(conn, run_id: str, stage: str, status: str, started: float, finished: float,
               metrics: dict | None, error: str | None = None) -> None:
    with conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO etl.pipeline_runs (run_id, stage, status, started_at, finished_at, seconds, metrics, error) "
            "VALUES (%s, %s, %s, to_timestamp(%s), to_timestamp(%s), %s, %s, %s)",
            (run_id, stage, status, started, finished, round(finished - started, 2),
             json.dumps(metrics, default=str) if metrics is not None else None, error))


def run(settings: Settings, store: StateStore, run_id: str) -> dict:
    state = store.load()
    years = state["pending_load_years"]
    out: dict = {"years_loaded": [], "dims_loaded": False}
    with connect(settings) as conn:
        apply_ddl(conn)
        if state["dims_pending_load"] or years:
            out["dims"] = load_dimensions(conn, settings)
            out["dims_loaded"] = True
        loads = []
        for y in years:
            res = load_fact_year(conn, settings, y, int(settings.warehouse["copy_batch_rows"]),
                                 settings.warehouse.get("load_strategy", "swap"))
            loads.append(res)
            with conn, conn.cursor() as cur:
                cur.execute("INSERT INTO etl.load_audit (run_id, table_name, partition_year, rows_loaded, seconds) "
                            "VALUES (%s, 'dw.fact_sales', %s, %s, %s)", (run_id, y, res["rows"], res["seconds"]))
            # Commit progress per year so a retry only reloads what is left.
            with store.transaction() as st:
                st["pending_load_years"] = [x for x in st["pending_load_years"] if x != y]
        out["years_loaded"] = [r["year"] for r in loads]
        out["fact_rows_loaded"] = sum(r["rows"] for r in loads)
        if years:
            out["reconciliation"] = reconcile(conn, settings, years)
        if out["dims_loaded"] or years:
            refresh_marts(conn)
        record_dq_results(conn, settings)
    with store.transaction() as st:
        st["dims_pending_load"] = False
    return out
