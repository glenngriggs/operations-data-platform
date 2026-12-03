import os

from airflow.providers.standard.operators.bash import BashOperator

PROJECT_DIR = os.environ.get("OPS_PROJECT_DIR", "/opt/ops")
DBT_ARGS = "--project-dir dbt --profiles-dir dbt --no-use-colors"
# One slot: DuckDB allows one process to open the warehouse file for writing, so tasks
# from the hourly and weekly DAGs take turns. Docker Compose creates the pool.
WAREHOUSE_POOL = "warehouse"


def shell(task_id: str, command: str) -> BashOperator:
    return BashOperator(task_id=task_id, bash_command=command, cwd=PROJECT_DIR, pool=WAREHOUSE_POOL)


def dbt(task_id: str, command: str) -> BashOperator:
    return shell(task_id, f"dbt {command} {DBT_ARGS}")
