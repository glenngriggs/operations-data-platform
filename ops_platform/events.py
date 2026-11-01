"""Event models shared by the generator (to serialize) and the loader (to validate)."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, model_validator

DischargeReason = Literal["family_home", "other_provider", "independent_living", "other"]
IncidentCategory = Literal[
    "fall", "medication_error", "behavioral", "injury", "elopement", "property_damage", "other"
]
Severity = Literal["low", "medium", "high", "critical"]
RoleId = Literal["DSP", "HM", "RN"]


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
    event_type: Literal["shift_started"] = "shift_started"
    shift_id: str
    staff_id: str
    role_id: RoleId
    scheduled_start: AwareDatetime
    scheduled_end: AwareDatetime

    @model_validator(mode="after")
    def _end_after_start(self) -> "ShiftStarted":
        if self.scheduled_end <= self.scheduled_start:
            raise ValueError("scheduled_end must be after scheduled_start")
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


Event = Annotated[
    ResidentAdmitted
    | ResidentDischarged
    | ResidentTransferred
    | ShiftStarted
    | ShiftEnded
    | IncidentReported,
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
}
TOPICS = sorted(set(TOPIC_BY_EVENT_TYPE.values()))


def topic_for(event: Event) -> str:
    return TOPIC_BY_EVENT_TYPE[event.event_type]


def parse_event(raw: bytes | str) -> Event:
    return event_adapter.validate_json(raw)
