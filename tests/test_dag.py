import sys
from pathlib import Path

import pytest

pytest.importorskip("airflow", reason="Airflow is not installed; the DAG runs in Docker")

from airflow.dag_processing.dagbag import DagBag  # noqa: E402

DAGS_DIR = Path(__file__).resolve().parent.parent / "dags"
# Airflow puts the DAGs folder on sys.path, so the DAGs import common.py from it.
# DagBag on its own does not.
sys.path.insert(0, str(DAGS_DIR))


def test_dag_loads_and_runs_layers_in_order():
    bag = DagBag(str(DAGS_DIR))
    assert bag.import_errors == {}

    dag = bag.dags["operations_pipeline"]
    order = []
    task = dag.get_task("load_batch")
    while task:
        order.append(task.task_id)
        downstream = list(task.downstream_list)
        assert len(downstream) <= 1
        task = downstream[0] if downstream else None

    assert order == [
        "load_batch",
        "source_freshness",
        "build_seeds",
        "build_staging",
        "build_intermediate",
        "build_marts",
        "build_features",
        "score_risk",
        "test_scores",
        "quality_summary",
    ]
    assert {t.pool for t in dag.tasks} == {"warehouse"}


def test_retrain_dag_starts_with_the_drift_check():
    bag = DagBag(str(DAGS_DIR))
    dag = bag.dags["staffing_risk_retrain"]
    assert [t.task_id for t in dag.get_task("check_drift").downstream_list] == ["retrain"]
    assert dag.get_task("check_drift").skip_on_exit_code == [99]
