from collections import defaultdict
from datetime import UTC, datetime, timedelta

import pytest

from ops_platform.events import (
    IncidentReported,
    LocationStaffingReported,
    ResidentAdmitted,
    ResidentDischarged,
    ResidentTransferred,
    ShiftEnded,
    ShiftScheduled,
    ShiftStaffingClosed,
    ShiftStarted,
)
from ops_platform.generator.simulation import Simulation
from ops_platform.generator.staffing import winter_intensity
from ops_platform.reference import load_holidays, load_locations

START = datetime(2026, 1, 1, tzinfo=UTC)
LOCATIONS = load_locations()
CAPACITY = {loc.location_id: loc.capacity for loc in LOCATIONS}
HOLIDAYS = load_holidays()


def backfill(seed: int = 7, days: int = 90, start: datetime = START):
    sim = Simulation(LOCATIONS, seed=seed, start=start, holidays=HOLIDAYS)
    return sim.advance(start + timedelta(days=days))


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
        "shift_scheduled",
        "shift_staffing_closed",
        "location_staffing_reported",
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


def test_nothing_happens_to_a_resident_before_they_arrive():
    for seed in range(200):
        arrived = {}
        for e in backfill(seed=seed, days=1):
            if isinstance(e, ResidentAdmitted):
                arrived[e.resident_id] = e.occurred_at
            elif isinstance(e, ResidentDischarged | ResidentTransferred | IncidentReported):
                assert e.occurred_at > arrived[e.resident_id]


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

    sim = Simulation(LOCATIONS, seed=7, start=START, holidays=HOLIDAYS)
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


def test_slots_are_published_a_week_ahead_and_closed_once(events):
    scheduled = {}
    closed = {}
    for e in events:
        if isinstance(e, ShiftScheduled):
            key = (e.location_id, e.shift_date, e.shift_type)
            assert key not in scheduled
            assert e.occurred_at.date() <= e.shift_date - timedelta(days=7) or (
                e.occurred_at == START
            )
            scheduled[key] = e
        elif isinstance(e, ShiftStaffingClosed):
            key = (e.location_id, e.shift_date, e.shift_type)
            assert key in scheduled, "a slot closed without being published"
            assert key not in closed
            assert e.occurred_at > scheduled[key].occurred_at
            assert (e.required_staff, e.scheduled_staff) == (
                scheduled[key].required_staff,
                scheduled[key].scheduled_staff,
            )
            assert e.scheduled_staff <= e.required_staff
            closed[key] = e
    assert closed


def test_weekly_reports_balance_headcount(events):
    reports = defaultdict(list)
    for e in events:
        if isinstance(e, LocationStaffingReported):
            reports[e.location_id].append(e)
    for location_id, rows in reports.items():
        assert all(r.headcount + r.open_positions == 2 * CAPACITY[location_id] for r in rows)
        assert [r.week_start.weekday() for r in rows] == [0] * len(rows)


def test_direct_care_shifts_carry_a_shift_type(events):
    for e in events:
        if isinstance(e, ShiftStarted):
            assert e.schema_version == 2 and e.shift_type is not None


@pytest.fixture(scope="module")
def two_years():
    closed = [
        e
        for e in backfill(seed=3, days=730, start=datetime(2024, 12, 2, tzinfo=UTC))
        if isinstance(e, ShiftStaffingClosed)
    ]
    assert len(closed) > 20_000
    return closed


def understaffed_rate(rows) -> float:
    return sum(r.worked_staff < r.required_staff for r in rows) / len(rows)


@pytest.mark.parametrize(
    ("riskier", "safer"),
    [
        (lambda r: r.shift_type == "overnight", lambda r: r.shift_type == "day"),
        (lambda r: r.shift_date.weekday() >= 5, lambda r: r.shift_date.weekday() < 5),
        (lambda r: r.shift_date in HOLIDAYS, lambda r: r.shift_date not in HOLIDAYS),
        (
            lambda r: winter_intensity(r.shift_date) > 0.7,
            lambda r: winter_intensity(r.shift_date) == 0,
        ),
        (
            lambda r: r.scheduled_staff < r.required_staff,
            lambda r: r.scheduled_staff == r.required_staff,
        ),
    ],
    ids=["overnight", "weekend", "holiday", "winter", "schedule_gap"],
)
def test_known_effects_raise_understaffing(two_years, riskier, safer):
    assert understaffed_rate([r for r in two_years if riskier(r)]) > understaffed_rate(
        [r for r in two_years if safer(r)]
    )
