"""Generate a short backfill, load it into a fresh DuckDB file, and run dbt build."""

import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from ops_platform.backfill import InMemoryConsumer, to_messages
from ops_platform.generator.simulation import Simulation
from ops_platform.loader.batch import Limits, run_batch
from ops_platform.loader.warehouse import DuckDBWarehouse
from ops_platform.reference import load_locations

# Next to the running interpreter first, so the test uses the virtualenv's dbt.
DBT = shutil.which("dbt", path=str(Path(sys.executable).parent)) or shutil.which("dbt")
DBT_DIR = Path(__file__).resolve().parent.parent / "dbt"
DAYS = 14

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(DBT is None, reason="dbt is not installed"),
]


def dbt(env: dict[str, str], tmp_path: Path, *args: str) -> str:
    # A subprocess, as Airflow runs it. dbt-duckdb also keeps its connection open
    # in-process, which would block the test from reading the file afterwards.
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


@pytest.fixture(scope="module")
def warehouse_path(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("e2e")
    path = tmp_path / "ops.duckdb"
    start = datetime(2026, 3, 1, tzinfo=UTC)
    events = Simulation(load_locations(), seed=5, start=start).advance(start + timedelta(days=DAYS))

    wh = DuckDBWarehouse(str(path))
    wh.ensure_tables()
    result = run_batch(InMemoryConsumer(to_messages(events)), wh, Limits(10**6, 60, 0))
    wh.close()
    assert result.inserted == len(events)

    env = os.environ | {"WAREHOUSE": "duckdb", "DUCKDB_PATH": str(path)}
    dbt(env, tmp_path, "build")
    dbt(env, tmp_path, "source", "freshness")
    summary = dbt(env, tmp_path, "run-operation", "quality_summary")
    assert "occupancy" in summary and "0 messages set aside" in summary
    return path


def test_marts_cover_every_location_and_day(warehouse_path):
    con = duckdb.connect(str(warehouse_path), read_only=True)
    rows, days, locations = con.execute(
        "select count(*), count(distinct date_day), count(distinct location_id)"
        " from marts.fct_census_daily"
    ).fetchone()
    assert locations == len(load_locations())
    assert days == DAYS
    assert rows == days * locations


def test_kpis_are_in_a_plausible_range(warehouse_path):
    con = duckdb.connect(str(warehouse_path), read_only=True)
    occupancy = con.execute(
        "select sum(census) * 1.0 / sum(capacity) from marts.fct_census_daily"
    ).fetchone()[0]
    coverage = con.execute(
        "select sum(worked_hours) / sum(scheduled_hours) from marts.fct_shift_coverage"
    ).fetchone()[0]
    assert 0.5 < occupancy <= 1.0
    assert 0.8 < coverage < 1.2
