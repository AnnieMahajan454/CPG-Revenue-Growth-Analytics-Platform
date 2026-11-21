"""Time the analytical queries in sql/analytics against the warehouse.

For each query: run EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) several times and
keep the median server-side execution time, plus the number of fact
partitions the plan actually scanned (partition pruning).

Index experiment: inside a transaction, drop the secondary fact indexes, time
the same queries, then ROLLBACK - the indexes are never really removed.

    python scripts/benchmark_sql.py --repeat 5
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.config import load_settings  # noqa: E402
from pipeline.warehouse.load import connect  # noqa: E402

QUERY_DIR = ROOT / "sql" / "analytics"
OUT = ROOT / "reports" / "benchmarks"
SECONDARY_INDEXES = ["dw.ix_fact_sales_product_date", "dw.ix_fact_sales_store_date", "dw.ix_fact_sales_promo"]


def _partitions_scanned(plan: dict) -> set[str]:
    found: set[str] = set()

    def walk(node):
        rel = node.get("Relation Name", "")
        if rel.startswith("fact_sales_y"):
            found.add(rel)
        for child in node.get("Plans", []):
            walk(child)
    walk(plan["Plan"])
    return found


def _node_types(plan: dict) -> set[str]:
    types: set[str] = set()

    def walk(node):
        if "fact_sales_y" in node.get("Relation Name", ""):
            types.add(node["Node Type"])
        for c in node.get("Plans", []):
            walk(c)
    walk(plan["Plan"])
    return types


def time_query(cur, sql: str, repeat: int) -> dict:
    times, plan = [], None
    for _ in range(repeat):
        cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql)
        plan = cur.fetchone()[0][0]
        times.append(plan["Execution Time"])
    return {"median_ms": round(statistics.median(times), 1), "min_ms": round(min(times), 1),
            "partitions_scanned": len(_partitions_scanned(plan)),
            "fact_scan_types": sorted(_node_types(plan))}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--repeat", type=int, default=5)
    args = p.parse_args()

    settings = load_settings()
    queries = {f.stem: f.read_text(encoding="utf-8").strip().rstrip(";") for f in sorted(QUERY_DIR.glob("*.sql"))}
    results: dict = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "repeat": args.repeat, "with_indexes": {}, "without_secondary_indexes": {}}
    with connect(settings) as conn:
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM dw.fact_sales")
        results["fact_rows"] = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_inherits WHERE inhparent = 'dw.fact_sales'::regclass")
        results["fact_partitions"] = cur.fetchone()[0]
        conn.commit()

        for name, sql in queries.items():
            results["with_indexes"][name] = time_query(cur, sql, args.repeat)
            print(f"{name:<32} indexed   {results['with_indexes'][name]}")
        conn.commit()

        # Same queries without the secondary indexes; rolled back afterwards.
        for idx in SECONDARY_INDEXES:
            cur.execute(f"DROP INDEX {idx}")
        for name, sql in queries.items():
            results["without_secondary_indexes"][name] = time_query(cur, sql, args.repeat)
            print(f"{name:<32} no-index  {results['without_secondary_indexes'][name]}")
        conn.rollback()

        cur.execute("SELECT indexname FROM pg_indexes WHERE schemaname='dw' AND tablename='fact_sales'")
        assert len(cur.fetchall()) >= 4, "indexes should be intact after rollback"

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sql_results_latest.json").write_text(json.dumps(results, indent=2))
    print(f"written {OUT / 'sql_results_latest.json'}")


if __name__ == "__main__":
    main()
