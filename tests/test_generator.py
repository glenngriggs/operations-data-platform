from collections import defaultdict
from datetime import UTC, datetime, timedelta

import pytest

from ops_platform.events import (
    IncidentReported,
    ResidentAdmitted,
    ResidentDischarged,
    ResidentTransferred,
    ShiftEnded,
    ShiftStarted,
)
from ops_platform.generator.simulation import Simulation
from ops_platform.reference import load_locations

START = datetime(2026, 1, 1, tzinfo=UTC)
LOCATIONS = load_locations()
CAPACITY = {loc.location_id: loc.capacity for loc in LOCATIONS}


def backfill(seed: int = 7, days: int = 90):
    sim = Simulation(LOCATIONS, seed=seed, start=START)
    return sim.advance(START + timedelta(days=days))


@pytest.fixture(scope="module")
def events():
    return backfill()


def test_events_come_out_in_time_order(events):
    times = [e.occurred_at for e in events]
    assert times == sorted(times)


def test_every_event_type_is_produced(events):
    assert {e.event_type for e in events} == {
        "resident_admitted",
        "resident_discharged",
        "resident_transferred",
        "shift_started",
        "shift_ended",
        "incident_reported",
    }


def test_resident_rules_hold_when_replayed(events):
    where: dict[str, str] = {}
    census: dict[str, int] = defaultdict(int)
    ever_admitted: set[str] = set()

    for e in events:
        match e:
            case ResidentAdmitted():
                assert e.resident_id not in ever_admitted, "resident admitted twice"
                ever_admitted.add(e.resident_id)
                where[e.resident_id] = e.location_id
                census[e.location_id] += 1
            case ResidentDischarged():
                assert where.pop(e.resident_id) == e.location_id
                census[e.location_id] -= 1
            case ResidentTransferred():
                assert where[e.resident_id] == e.location_id
                where[e.resident_id] = e.to_location_id
                census[e.location_id] -= 1
                census[e.to_location_id] += 1
            case IncidentReported():
                assert where.get(e.resident_id) == e.location_id
        for location_id, count in census.items():
            assert 0 <= count <= CAPACITY[location_id]


def test_shifts_end_after_they_start_and_never_overlap(events):
    started = {e.shift_id: e for e in events if isinstance(e, ShiftStarted)}
    ended = {e.shift_id: e for e in events if isinstance(e, ShiftEnded)}
    assert ended.keys() <= started.keys()

    spans_by_staff = defaultdict(list)
    for shift_id, end in ended.items():
        start = started[shift_id]
        assert end.occurred_at > start.occurred_at
        assert (end.staff_id, end.location_id) == (start.staff_id, start.location_id)
        spans_by_staff[start.staff_id].append((start.occurred_at, end.occurred_at))

    for spans in spans_by_staff.values():
        spans.sort()
        for (_, prev_end), (next_start, _) in zip(spans, spans[1:], strict=False):
            assert next_start > prev_end


def test_same_seed_gives_identical_events(events):
    again = backfill()
    assert [e.model_dump_json() for e in again] == [e.model_dump_json() for e in events]


def test_different_seed_gives_different_events(events):
    other = backfill(seed=8)
    assert [e.event_id for e in other[:50]] != [e.event_id for e in events[:50]]


def test_advancing_in_steps_matches_one_backfill():
    one_go = backfill(days=10)

    sim = Simulation(LOCATIONS, seed=7, start=START)
    stepped = []
    t = START
    while t < START + timedelta(days=10):
        t += timedelta(minutes=97)
        stepped.extend(sim.advance(min(t, START + timedelta(days=10))))

    assert [e.event_id for e in stepped] == [e.event_id for e in one_go]


def test_start_must_be_midnight_with_a_time_zone():
    with pytest.raises(ValueError, match="midnight"):
        Simulation(LOCATIONS, seed=1, start=START + timedelta(hours=3))
    with pytest.raises(ValueError, match="timezone"):
        Simulation(LOCATIONS, seed=1, start=START.replace(tzinfo=None))
