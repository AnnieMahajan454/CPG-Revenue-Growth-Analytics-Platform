"""Command-line entry point for the pipeline.

    python -m pipeline.run --stage bronze|silver|dq-gate|gold|load|all
    python -m pipeline.run --stage status
    python -m pipeline.run --stage has-new-files     # exit 0 if new files, 99 if none
    python -m pipeline.run --stage reset --yes       # wipe lake + state (local only)

Each stage is independently runnable (that is how Airflow calls them) and
logs a run record to ``<lake>/_state/run_history.jsonl`` and, when the
warehouse is reachable, to ``etl.pipeline_runs``.
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import time
import traceback
from datetime import datetime, timezone

from .config import Settings, load_settings
from .logging_config import setup_logging
from .quality.report import DataQualityError, read_latest
from .state import StateStore

log = logging.getLogger("pipeline")

SPARK_STAGES = ("bronze", "silver", "gold")
EXIT_NO_NEW_FILES = 99


def _spark(settings: Settings):
    from .spark import get_spark  # imported lazily: non-Spark stages start fast
    return get_spark(settings)


def stage_bronze(settings, store, run_id, spark):
    from .bronze import ingest
    return ingest.run(spark, settings, store, run_id)


def stage_silver(settings, store, run_id, spark):
    from .silver import products, sales
    return {"products": products.run(spark, settings, store, run_id),
            "sales": sales.run(spark, settings, store, run_id)}


def stage_dq_gate(settings, store, run_id, spark=None):
    """Fail if the latest DQ report of any dataset has status 'failed'."""
    out = {}
    for dataset in ("products", "sales"):
        rep = read_latest(settings.reports_dir, dataset)
        if rep is None:
            raise DataQualityError(f"no DQ report found for {dataset}; run the silver stage first")
        out[dataset] = {"status": rep["status"], "run_id": rep["run_id"],
                        "failed_warnings": rep["failed_warning_checks"]}
        if rep["status"] == "failed":
            raise DataQualityError(f"{dataset}: failed checks {rep['failed_error_checks']}")
    return out


def stage_gold(settings, store, run_id, spark):
    from .gold import build
    return build.run(spark, settings, store, run_id)


def stage_load(settings, store, run_id, spark=None):
    from .warehouse import load
    return load.run(settings, store, run_id)


STAGES = {
    "bronze": stage_bronze,
    "silver": stage_silver,
    "dq-gate": stage_dq_gate,
    "gold": stage_gold,
    "load": stage_load,
}
ORDER = ["bronze", "silver", "dq-gate", "gold", "load"]


def _record(settings, store, run_id, stage, status, t0, t1, metrics, error=None):
    rec = {"run_id": run_id, "stage": stage, "status": status,
           "started_at": datetime.fromtimestamp(t0, timezone.utc).isoformat(),
           "seconds": round(t1 - t0, 2), "metrics": metrics, "error": error}
    store.append_history(rec)
    if settings.warehouse.get("password"):
        try:
            from .warehouse.load import connect, record_run
            with connect(settings) as conn:
                record_run(conn, run_id, stage, status, t0, t1, metrics, error)
        except Exception as exc:  # warehouse logging is best-effort
            log.debug("could not write run record to warehouse: %s", exc)


def run_stage(name: str, settings: Settings, store: StateStore, run_id: str, spark=None) -> dict:
    t0 = time.time()
    log.info("stage %s: start", name)
    try:
        if name in SPARK_STAGES and spark is None:
            spark = _spark(settings)
        metrics = STAGES[name](settings, store, run_id, spark)
    except Exception as exc:
        t1 = time.time()
        log.error("stage %s: FAILED after %.1fs: %s", name, t1 - t0, exc)
        _record(settings, store, run_id, name, "failed", t0, t1, None,
                f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=5)}")
        raise
    t1 = time.time()
    log.info("stage %s: success in %.1fs", name, t1 - t0)
    _record(settings, store, run_id, name, "success", t0, t1, metrics)
    return metrics


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="CPG data platform pipeline")
    p.add_argument("--stage", required=True,
                   choices=ORDER + ["all", "status", "has-new-files", "reset", "init-warehouse"])
    p.add_argument("--run-id", default=None, help="defaults to a UTC timestamp")
    p.add_argument("--yes", action="store_true", help="confirm destructive reset")
    args = p.parse_args(argv)

    run_id = args.run_id or datetime.now(timezone.utc).strftime("manual__%Y%m%dT%H%M%SZ")
    setup_logging(run_id)
    settings = load_settings()
    store = StateStore(settings.state_dir)

    if args.stage == "status":
        state = store.load()
        summary = {k: v for k, v in state.items() if k != "files"}
        summary["files_ingested"] = len(state["files"])
        print(json.dumps(summary, indent=2))
        return 0

    if args.stage == "has-new-files":
        from .bronze.discovery import pending_files
        pending = pending_files(settings, store)
        log.info("new files in landing: %s", pending or "none")
        return 0 if pending else EXIT_NO_NEW_FILES

    if args.stage == "init-warehouse":
        from .warehouse.load import apply_ddl, connect
        with connect(settings) as conn:
            apply_ddl(conn)
        return 0

    if args.stage == "reset":
        if "://" in settings.lake_root:
            log.error("reset is only supported for a local lake")
            return 2
        if not args.yes:
            log.error("reset deletes %s - pass --yes to confirm", settings.lake_root)
            return 2
        shutil.rmtree(settings.lake_root, ignore_errors=True)
        log.info("removed %s", settings.lake_root)
        return 0

    stages = ORDER if args.stage == "all" else [args.stage]
    spark = None
    try:
        for name in stages:
            if name in SPARK_STAGES and spark is None:
                spark = _spark(settings)
            run_stage(name, settings, store, run_id, spark)
    except DataQualityError:
        return 3
    except Exception:
        return 1
    finally:
        if spark is not None:
            spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
