"""Hourly pipeline: load a batch from Kafka, build dbt one layer at a time, then summarize.

Every task is a shell command a developer can run by hand from the project directory.
"""

import os
from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

PROJECT_DIR = os.environ.get("OPS_PROJECT_DIR", "/opt/ops")
DBT_ARGS = "--project-dir dbt --profiles-dir dbt --no-use-colors"


def dbt(task_id: str, command: str) -> BashOperator:
    return BashOperator(
        task_id=task_id,
        bash_command=f"dbt {command} {DBT_ARGS}",
        cwd=PROJECT_DIR,
    )


with DAG(
    dag_id="operations_pipeline",
    description="Kafka to raw tables, then dbt staging, intermediate and marts",
    schedule="@hourly",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    # DuckDB allows one writer at a time, so runs must not overlap.
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=2)},
    tags=["operations"],
) as dag:
    load_batch = BashOperator(
        task_id="load_batch",
        bash_command="python -m ops_platform.loader",
        cwd=PROJECT_DIR,
    )
    source_freshness = dbt("source_freshness", "source freshness")
    # buildable runs a test once all the models it reads exist, so a test that joins
    # marts to an intermediate model waits for the marts step instead of failing early.
    build_seeds = dbt("build_seeds", "build --select resource_type:seed")
    build_staging = dbt("build_staging", "build --select staging --indirect-selection buildable")
    build_intermediate = dbt(
        "build_intermediate", "build --select intermediate --indirect-selection buildable"
    )
    build_marts = dbt("build_marts", "build --select marts --indirect-selection buildable")
    quality_summary = dbt("quality_summary", "run-operation quality_summary")

    (
        load_batch
        >> source_freshness
        >> build_seeds
        >> build_staging
        >> build_intermediate
        >> build_marts
        >> quality_summary
    )
