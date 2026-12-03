"""Features for a slot must not change when data from after its prediction time is added.

Two warehouses get the same simulated events. One has everything; the other only what
was known at a cutoff: events before it, plus the slots published at that moment. In
the second, weekly reports from the cutoff on are kept but with different numbers, so a
feature that reads one shows a difference even in a week when nothing really changed.
For slots published at or before the cutoff, both must produce identical features.

The cutoff is a Monday midnight, when slots are published and weekly reports arrive,
and overnight slots from the night before are still running.
"""

from datetime import UTC, datetime, timedelta

import duckdb
import pytest

from ops_platform.events import LocationStaffingReported, ShiftScheduled
from ops_platform.generator.simulation import Simulation
from ops_platform.reference import load_holidays, load_locations
from tests.warehouse import DBT, dbt, load

START = datetime(2026, 1, 5, tzinfo=UTC)
CUTOFF = START + timedelta(days=49)
LABELS = {"is_closed", "is_understaffed"}

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(DBT is None, reason="dbt is not installed"),
]


def features_before_cutoff(tmp_path, name: str, events) -> dict[tuple, dict]:
    path = tmp_path / f"{name}.duckdb"
    load(path, events)
    dbt(
        path,
        tmp_path / name,
        "build",
        "--select",
        "+feat_shift_risk",
        "--indirect-selection",
        "buildable",
    )
    con = duckdb.connect(str(path), read_only=True)
    cursor = con.execute(
        "select * from features.feat_shift_risk where prediction_time <= ?",
        [CUTOFF.replace(tzinfo=None)],
    )
    columns = [c[0] for c in cursor.description]
    rows = {}
    for values in cursor.fetchall():
        row = dict(zip(columns, values, strict=True))
        key = (row["location_id"], row["shift_date"], row["shift_type"])
        rows[key] = {
            c: round(v, 9) if isinstance(v, float) else v for c, v in row.items() if c not in LABELS
        }
    return rows


def test_features_only_use_data_from_before_the_prediction_time(tmp_path):
    sim = Simulation(load_locations(), seed=9, start=START, holidays=load_holidays())
    events = sim.advance(START + timedelta(days=70))
    known_at_cutoff = []
    for e in events:
        if e.occurred_at < CUTOFF or (isinstance(e, ShiftScheduled) and e.occurred_at == CUTOFF):
            known_at_cutoff.append(e)
        elif isinstance(e, LocationStaffingReported):
            moved = min(3, e.headcount)
            known_at_cutoff.append(
                e.model_copy(
                    update={
                        "headcount": e.headcount - moved,
                        "open_positions": e.open_positions + moved,
                        "separations": e.separations + 2,
                    }
                )
            )
    assert CUTOFF.weekday() == 0

    full = features_before_cutoff(tmp_path, "full", events)
    truncated = features_before_cutoff(tmp_path, "truncated", known_at_cutoff)

    assert full.keys() == truncated.keys()
    assert len(full) > 1000
    at_cutoff = [
        k for k, row in full.items() if row["prediction_time"] == CUTOFF.replace(tzinfo=None)
    ]
    assert len(at_cutoff) >= 30
    changed = [key for key in full if full[key] != truncated[key]]
    assert not changed, f"{len(changed)} slots have features that use later data: {changed[:3]}"
