"""Generate a short backfill, load it into a fresh DuckDB file, and run dbt build."""

from datetime import UTC, datetime, timedelta

import duckdb
import pytest

from ops_platform.generator.simulation import Simulation
from ops_platform.reference import load_holidays, load_locations
from tests.warehouse import DBT, dbt, load

DAYS = 14

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(DBT is None, reason="dbt is not installed"),
]


@pytest.fixture(scope="module")
def warehouse_path(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("e2e")
    path = tmp_path / "ops.duckdb"
    start = datetime(2026, 3, 1, tzinfo=UTC)
    sim = Simulation(load_locations(), seed=5, start=start, holidays=load_holidays())
    load(path, sim.advance(start + timedelta(days=DAYS)))

    dbt(path, tmp_path, "build")
    dbt(path, tmp_path, "source", "freshness")
    summary = dbt(path, tmp_path, "run-operation", "quality_summary")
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
