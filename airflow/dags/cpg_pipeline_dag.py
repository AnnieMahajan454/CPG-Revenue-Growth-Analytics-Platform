"""Airflow DAG: CPG medallion pipeline.

    has_new_files >> bronze_ingest >> silver_transform >> data_quality_gate
                  >> gold_build >> warehouse_load

* ``has_new_files`` exits with code 99 when the landing zone holds no new
  files; BashOperator turns that into a *skip*, so downstream tasks are
  skipped instead of reprocessing anything.
* Each task calls the same CLI used for local runs, so behaviour is identical
  inside and outside Airflow, and every stage is idempotent (safe to retry).
* Transient failures (I/O, database connection) are retried; the data
  quality gate is not, because re-running it cannot fix bad data.
* ``max_active_runs=1`` prevents two runs writing the same partitions.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator

log = logging.getLogger(__name__)

PROJECT = "/opt/project"
CLI = f"cd {PROJECT} && python -m pipeline.run --run-id '{{{{ run_id }}}}' --stage"


def _on_failure(context) -> None:
    ti = context["task_instance"]
    # Hook point for alerting (Slack / email / SNS); kept as a log line locally.
    log.error("PIPELINE FAILURE dag=%s task=%s run=%s try=%s log=%s",
              ti.dag_id, ti.task_id, context["run_id"], ti.try_number, ti.log_url)


def _on_success(context) -> None:
    log.info("pipeline run %s finished successfully", context["run_id"])


default_args = {
    "owner": "data-engineering",
    "retries": 2,
    "retry_delay": timedelta(minutes=2),
    "retry_exponential_backoff": True,
    "execution_timeout": timedelta(minutes=60),
    "on_failure_callback": _on_failure,
}

with DAG(
    dag_id="cpg_medallion_pipeline",
    description="Landing -> Bronze -> Silver (+DQ) -> Gold star schema -> PostgreSQL",
    default_args=default_args,
    start_date=datetime(2026, 1, 1),
    schedule="@daily",
    catchup=False,
    max_active_runs=1,
    on_success_callback=_on_success,
    tags=["cpg", "medallion", "spark"],
    doc_md=__doc__,
) as dag:

    has_new_files = BashOperator(
        task_id="has_new_files",
        bash_command=f"{CLI} has-new-files",
        skip_on_exit_code=99,
        retries=0,
    )

    bronze = BashOperator(task_id="bronze_ingest", bash_command=f"{CLI} bronze")

    silver = BashOperator(task_id="silver_transform", bash_command=f"{CLI} silver")

    dq_gate = BashOperator(
        task_id="data_quality_gate",
        bash_command=f"{CLI} dq-gate",
        retries=0,
    )

    gold = BashOperator(task_id="gold_build", bash_command=f"{CLI} gold")

    load = BashOperator(task_id="warehouse_load", bash_command=f"{CLI} load")

    has_new_files >> bronze >> silver >> dq_gate >> gold >> load
