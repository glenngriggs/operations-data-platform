"""Event models shared by the generator (to serialize) and the loader (to validate)."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, model_validator

DischargeReason = Literal["family_home", "other_provider", "independent_living", "other"]
IncidentCategory = Literal[
    "fall", "medication_error", "behavioral", "injury", "elopement", "property_damage", "other"
]
Severity = Literal["low", "medium", "high", "critical"]
RoleId = Literal["DSP", "HM", "RN"]
ShiftType = Literal["day", "evening", "overnight"]


class EventBase(BaseModel):
    model_config = ConfigDict(frozen=True)

    event_id: UUID
    schema_version: Literal[1] = 1
    occurred_at: AwareDatetime
    location_id: str = Field(min_length=1)


class ResidentAdmitted(EventBase):
    event_type: Literal["resident_admitted"] = "resident_admitted"
    resident_id: str


class ResidentDischarged(EventBase):
    event_type: Literal["resident_discharged"] = "resident_discharged"
    resident_id: str
    discharge_reason: DischargeReason


class ResidentTransferred(EventBase):
    """location_id is the location the resident leaves."""

    event_type: Literal["resident_transferred"] = "resident_transferred"
    resident_id: str
    to_location_id: str

    @model_validator(mode="after")
    def _different_locations(self) -> "ResidentTransferred":
        if self.to_location_id == self.location_id:
            raise ValueError("a transfer must move the resident to a different location")
        return self


class ShiftStarted(EventBase):
    """Version 2 added shift_type. Version 1 messages are still accepted without it."""

    event_type: Literal["shift_started"] = "shift_started"
    schema_version: Literal[1, 2] = 2
    shift_id: str
    staff_id: str
    role_id: RoleId
    scheduled_start: AwareDatetime
    scheduled_end: AwareDatetime
    shift_type: ShiftType | None = None

    @model_validator(mode="after")
    def _check(self) -> "ShiftStarted":
        if self.scheduled_end <= self.scheduled_start:
            raise ValueError("scheduled_end must be after scheduled_start")
        if self.schema_version >= 2 and self.shift_type is None:
            raise ValueError("shift_type is required from schema_version 2")
        return self


class ShiftEnded(EventBase):
    event_type: Literal["shift_ended"] = "shift_ended"
    shift_id: str
    staff_id: str
    role_id: RoleId


class IncidentReported(EventBase):
    event_type: Literal["incident_reported"] = "incident_reported"
    incident_id: str
    resident_id: str
    category: IncidentCategory
    severity: Severity


class ShiftScheduled(EventBase):
    """A staffing slot as published, a week before the shift."""

    event_type: Literal["shift_scheduled"] = "shift_scheduled"
    shift_date: date
    shift_type: ShiftType
    required_staff: int = Field(ge=0)
    scheduled_staff: int = Field(ge=0)


class ShiftStaffingClosed(EventBase):
    """How a staffing slot actually went, reported once the shift is over."""

    event_type: Literal["shift_staffing_closed"] = "shift_staffing_closed"
    shift_date: date
    shift_type: ShiftType
    required_staff: int = Field(ge=0)
    scheduled_staff: int = Field(ge=0)
    call_outs: int = Field(ge=0)
    overtime_staff: int = Field(ge=0)
    agency_staff: int = Field(ge=0)
    worked_staff: int = Field(ge=0)
    worked_hours: float = Field(ge=0)
    overtime_hours: float = Field(ge=0)

    @model_validator(mode="after")
    def _counts_add_up(self) -> "ShiftStaffingClosed":
        expected = self.scheduled_staff - self.call_outs + self.overtime_staff + self.agency_staff
        if self.worked_staff != expected:
            raise ValueError("worked_staff must equal scheduled - call_outs + overtime + agency")
        return self


class LocationStaffingReported(EventBase):
    """Weekly staffing position of a location, for the week starting week_start."""

    event_type: Literal["location_staffing_reported"] = "location_staffing_reported"
    week_start: date
    headcount: int = Field(ge=0)
    open_positions: int = Field(ge=0)
    new_hires: int = Field(ge=0)
    separations: int = Field(ge=0)


Event = Annotated[
    ResidentAdmitted
    | ResidentDischarged
    | ResidentTransferred
    | ShiftStarted
    | ShiftEnded
    | IncidentReported
    | ShiftScheduled
    | ShiftStaffingClosed
    | LocationStaffingReported,
    Field(discriminator="event_type"),
]

event_adapter: TypeAdapter[Event] = TypeAdapter(Event)

TOPIC_BY_EVENT_TYPE: dict[str, str] = {
    "resident_admitted": "ops.residents",
    "resident_discharged": "ops.residents",
    "resident_transferred": "ops.residents",
    "shift_started": "ops.shifts",
    "shift_ended": "ops.shifts",
    "incident_reported": "ops.incidents",
    "shift_scheduled": "ops.staffing",
    "shift_staffing_closed": "ops.staffing",
    "location_staffing_reported": "ops.staffing",
}
TOPICS = sorted(set(TOPIC_BY_EVENT_TYPE.values()))


def topic_for(event: Event) -> str:
    return TOPIC_BY_EVENT_TYPE[event.event_type]


def parse_event(raw: bytes | str) -> Event:
    return event_adapter.validate_json(raw)
