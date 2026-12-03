"""Hourly pipeline: load a batch from Kafka, build dbt one layer at a time, score
staffing risk, then summarize.

Every task is a shell command a developer can run by hand from the project directory.
"""

from datetime import datetime, timedelta

from airflow.sdk import DAG
from common import dbt, shell

with DAG(
    dag_id="operations_pipeline",
    description="Kafka to raw tables, dbt staging to marts and features, then risk scores",
    schedule="@hourly",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    # DuckDB allows one writer at a time, so runs must not overlap.
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=2)},
    tags=["operations"],
) as dag:
    load_batch = shell("load_batch", "python -m ops_platform.loader")
    source_freshness = dbt("source_freshness", "source freshness --select source:raw")
    # buildable runs a test once all the models it reads exist, so a test that joins
    # marts to an intermediate model waits for the marts step instead of failing early.
    build_seeds = dbt("build_seeds", "build --select resource_type:seed")
    build_staging = dbt("build_staging", "build --select staging --indirect-selection buildable")
    build_intermediate = dbt(
        "build_intermediate", "build --select intermediate --indirect-selection buildable"
    )
    build_marts = dbt("build_marts", "build --select marts --indirect-selection buildable")
    build_features = dbt("build_features", "build --select features --indirect-selection buildable")
    # Trains a first model if none is saved yet; the weekly DAG retrains after that.
    score_risk = shell("score_risk", "python -m ops_platform.risk score")
    test_scores = dbt("test_scores", "test --select source:ml")
    quality_summary = dbt("quality_summary", "run-operation quality_summary")

    (
        load_batch
        >> source_freshness
        >> build_seeds
        >> build_staging
        >> build_intermediate
        >> build_marts
        >> build_features
        >> score_risk
        >> test_scores
        >> quality_summary
    )
