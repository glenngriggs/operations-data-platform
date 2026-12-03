"""Helpers for tests that build a real DuckDB warehouse and run dbt against it."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from ops_platform.backfill import InMemoryConsumer, to_messages
from ops_platform.events import Event
from ops_platform.loader.batch import Limits, run_batch
from ops_platform.loader.warehouse import DuckDBWarehouse

# Next to the running interpreter first, so the tests use the virtualenv's dbt.
DBT = shutil.which("dbt", path=str(Path(sys.executable).parent)) or shutil.which("dbt")
DBT_DIR = Path(__file__).resolve().parent.parent / "dbt"


def load(path: Path, events: list[Event]) -> None:
    wh = DuckDBWarehouse(str(path))
    wh.ensure_tables()
    result = run_batch(InMemoryConsumer(to_messages(events)), wh, Limits(10**7, 600, 0))
    wh.close()
    assert result.inserted == len(events)


def dbt(path: Path, tmp_path: Path, *args: str) -> str:
    # A subprocess, as Airflow runs it. dbt-duckdb also keeps its connection open
    # in-process, which would block the test from reading the file afterwards.
    env = os.environ | {"WAREHOUSE": "duckdb", "DUCKDB_PATH": str(path)}
    result = subprocess.run(
        [
            DBT, *args,
            "--project-dir", str(DBT_DIR),
            "--profiles-dir", str(DBT_DIR),
            "--target-path", str(tmp_path / "target"),
            "--log-path", str(tmp_path / "logs"),
        ],
        env=env, capture_output=True, text=True,
    )  # fmt: skip
    assert result.returncode == 0, f"dbt {' '.join(args)} failed:\n{result.stdout[-3000:]}"
    return result.stdout
