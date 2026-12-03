"""Weekly: check the staffing risk model's inputs for drift, and retrain when needed.

check_drift exits 99 when the model is fine, which BashOperator treats as skipped, so
the retrain and scoring tasks after it are skipped too.
"""

from datetime import datetime, timedelta

from airflow.sdk import DAG
from common import dbt, shell

with DAG(
    dag_id="staffing_risk_retrain",
    description="Drift check on model inputs, then retrain and rescore if needed",
    schedule="0 6 * * 1",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=5)},
    tags=["operations", "ml"],
) as dag:
    check_drift = shell("check_drift", "python -m ops_platform.risk drift")
    retrain = shell("retrain", "python -m ops_platform.risk train")
    rescore = shell("rescore", "python -m ops_platform.risk score")
    test_scores = dbt("test_scores", "test --select source:ml")
    report = shell("report", "python -m ops_platform.risk report")

    check_drift >> retrain >> rescore >> test_scores >> report
