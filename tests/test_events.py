import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from ops_platform.events import (
    ResidentAdmitted,
    ShiftStaffingClosed,
    ShiftStarted,
    parse_event,
    topic_for,
)

T0 = datetime(2026, 1, 5, 7, 0, tzinfo=UTC)


def test_round_trip_through_json():
    event = ResidentAdmitted(
        event_id=uuid.uuid4(), occurred_at=T0, location_id="LOC-NE-01", resident_id="RES-00001"
    )
    parsed = parse_event(event.model_dump_json())
    assert parsed == event
    assert topic_for(parsed) == "ops.residents"


def test_unknown_event_type_is_rejected():
    raw = json.dumps(
        {
            "event_id": str(uuid.uuid4()),
            "event_type": "resident_teleported",
            "schema_version": 1,
            "occurred_at": T0.isoformat(),
            "location_id": "LOC-NE-01",
        }
    )
    with pytest.raises(ValidationError):
        parse_event(raw)


def test_unknown_schema_version_is_rejected():
    event = ResidentAdmitted(
        event_id=uuid.uuid4(), occurred_at=T0, location_id="LOC-NE-01", resident_id="RES-00001"
    )
    raw = event.model_dump() | {"schema_version": 2}
    with pytest.raises(ValidationError):
        parse_event(json.dumps(raw, default=str))


def test_timestamps_must_carry_a_time_zone():
    with pytest.raises(ValidationError):
        ResidentAdmitted(
            event_id=uuid.uuid4(),
            occurred_at=datetime(2026, 1, 5),
            location_id="LOC-NE-01",
            resident_id="RES-00001",
        )


def test_shift_cannot_be_scheduled_to_end_before_it_starts():
    with pytest.raises(ValidationError):
        ShiftStarted(
            event_id=uuid.uuid4(),
            occurred_at=T0,
            location_id="LOC-NE-01",
            shift_id="SHF-000001",
            staff_id="STF-0001",
            role_id="DSP",
            scheduled_start=T0,
            scheduled_end=T0,
        )


def test_version_1_shift_started_is_still_accepted():
    raw = {
        "event_id": str(uuid.uuid4()),
        "event_type": "shift_started",
        "schema_version": 1,
        "occurred_at": T0.isoformat(),
        "location_id": "LOC-NE-01",
        "shift_id": "SHF-000001",
        "staff_id": "STF-0001",
        "role_id": "DSP",
        "scheduled_start": T0.isoformat(),
        "scheduled_end": (T0 + timedelta(hours=8)).isoformat(),
    }
    assert parse_event(json.dumps(raw)).shift_type is None
    with pytest.raises(ValidationError, match="shift_type"):
        parse_event(json.dumps(raw | {"schema_version": 2}))


def test_staffing_counts_must_add_up():
    with pytest.raises(ValidationError, match="worked_staff"):
        ShiftStaffingClosed(
            event_id=uuid.uuid4(),
            occurred_at=T0,
            location_id="LOC-NE-01",
            shift_date=T0.date(),
            shift_type="day",
            required_staff=2,
            scheduled_staff=2,
            call_outs=1,
            overtime_staff=0,
            agency_staff=0,
            worked_staff=2,
            worked_hours=16,
            overtime_hours=0,
        )
