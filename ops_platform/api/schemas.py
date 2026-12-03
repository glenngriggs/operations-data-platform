from datetime import date, datetime, timedelta
from typing import Self

from pydantic import BaseModel, Field, model_validator

from ops_platform.events import ShiftType


class PlannedShift(BaseModel):
    shift_date: date
    shift_type: ShiftType
    required_staff: int = Field(ge=1, le=100)
    scheduled_staff: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def _scheduled_within_required(self) -> Self:
        if self.scheduled_staff > self.required_staff:
            raise ValueError("scheduled_staff cannot be more than required_staff")
        return self


class WeekRequest(BaseModel):
    location_id: str = Field(min_length=1, max_length=32)
    week_start: date = Field(description="The Monday the week starts on")
    shifts: list[PlannedShift] = Field(min_length=1, max_length=21)

    @model_validator(mode="after")
    def _one_week(self) -> Self:
        if self.week_start.isoweekday() != 1:
            raise ValueError("week_start must be a Monday")
        week_end = self.week_start + timedelta(days=6)
        seen = set()
        for shift in self.shifts:
            if not self.week_start <= shift.shift_date <= week_end:
                raise ValueError(f"{shift.shift_date} is outside the week of {self.week_start}")
            key = (shift.shift_date, shift.shift_type)
            if key in seen:
                raise ValueError(f"{shift.shift_date} {shift.shift_type} appears more than once")
            seen.add(key)
        return self


class ShiftRisk(BaseModel):
    shift_date: date
    shift_type: ShiftType
    probability: float
    is_alert: bool
    top_reasons: list[str]


class WeekResponse(BaseModel):
    location_id: str
    model_version: str
    alert_threshold: float
    history_as_of: date
    shifts: list[ShiftRisk]


class LocationRisk(BaseModel):
    location_id: str
    week_start: date
    risk_score: float
    is_elevated: bool
    top_signals: list[str]
    signals: dict[str, float | None]
    method_version: str
    scored_at: datetime
