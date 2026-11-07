from pathlib import Path

import pytest

pytest.importorskip("airflow", reason="Airflow is not installed; the DAG runs in Docker")

from airflow.dag_processing.dagbag import DagBag  # noqa: E402

DAGS_DIR = Path(__file__).resolve().parent.parent / "dags"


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
        "quality_summary",
    ]
