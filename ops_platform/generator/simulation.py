"""Simulates sites one hour at a time and emits the events that result.

All randomness comes from one seeded random.Random, including event IDs, so a seed and a
start time always produce the same events. Backfill and continuous mode both go through
advance(), which simulates whole hours in order, so splitting a run into several
advance() calls does not change what is produced.
"""

import heapq
import itertools
import random
import uuid
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ops_platform.events import (
    Event,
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
from ops_platform.generator.staffing import (
    AGENCY_CHANCE,
    AGENCY_CHANCE_HARD_SHIFT,
    NEW_HIRE_DAYS,
    OVERTIME_COVER_CHANCE,
    SHIFT_HOURS,
    SHIFT_START_HOUR,
    WEEKLY_HIRE_CHANCE,
    call_out_probability,
    is_hard_shift,
    required_staff,
    scheduling_rate,
    separation_probability,
)
from ops_platform.reference import Location

HOUR = timedelta(hours=1)
MIN_REST = timedelta(hours=8)
SCHEDULE_LEAD = timedelta(days=7)

# Daily rates. Real stays last for years; these are high enough that 90 days of history
# show admissions, discharges and transfers.
INITIAL_OCCUPANCY = 0.8
ADMIT_RATE_PER_VACANT_BED = 0.08
DISCHARGE_RATE = 0.004
TRANSFER_RATE = 0.002
INCIDENT_RATE = 0.03

DISCHARGE_REASONS = (["family_home", "other_provider", "independent_living", "other"], [3, 4, 2, 1])
INCIDENT_CATEGORIES = (
    ["fall", "medication_error", "behavioral", "injury", "elopement", "property_damage", "other"],
    [25, 15, 30, 12, 3, 7, 8],
)
SEVERITIES = (["low", "medium", "high", "critical"], [60, 30, 8, 2])


@dataclass
class Staff:
    staff_id: str
    role_id: str
    available_at: datetime
    hired_at: datetime | None = None


@dataclass(frozen=True)
class _Slot:
    required: int
    scheduled: int


@dataclass(frozen=True)
class _Action:
    at: datetime
    kind: str
    location_id: str
    resident_id: str | None = None


class Simulation:
    def __init__(
        self,
        locations: list[Location],
        seed: int,
        start: datetime,
        holidays: Iterable[date] = (),
    ) -> None:
        if start.tzinfo is None:
            raise ValueError("start must be timezone-aware")
        if start != start.replace(hour=0, minute=0, second=0, microsecond=0):
            raise ValueError(f"start must be midnight, got {start.isoformat()}")
        if not locations:
            raise ValueError("at least one location is required")

        self._rng = random.Random(seed)
        self._locations = sorted(locations, key=lambda loc: loc.location_id)
        self._by_id = {loc.location_id: loc for loc in self._locations}
        self._residents: dict[str, set[str]] = {loc.location_id: set() for loc in self._locations}
        self._arrived_at: dict[str, datetime] = {}
        self._clock = start
        self._queue: list[tuple[datetime, int, Event]] = []
        self._seq = itertools.count()
        self._resident_ids = itertools.count(1)
        self._shift_ids = itertools.count(1)
        self._incident_ids = itertools.count(1)
        self._staff_ids = itertools.count(1)
        self._agency_ids = itertools.count(1)
        self._start = start
        self._holidays = set(holidays)
        self._slots: dict[tuple[str, date, str], _Slot] = {}
        # Each location has its own underlying turnover, so some are persistently harder
        # to staff than others.
        self._turnover = {
            loc.location_id: self._rng.uniform(0.003, 0.02) for loc in self._locations
        }
        self._target_dsps = {loc.location_id: 2 * loc.capacity for loc in self._locations}
        self._recent_hours: dict[str, deque[tuple[float, float]]] = {
            loc.location_id: deque(maxlen=14) for loc in self._locations
        }

        def hire(role_id: str) -> Staff:
            return Staff(self._next_staff_id(), role_id, available_at=start)

        self._staff: dict[str, list[Staff]] = {
            loc.location_id: [hire("DSP") for _ in range(2 * loc.capacity)] + [hire("HM")]
            for loc in self._locations
        }
        self._nurses = {
            region: hire("RN") for region in sorted({loc.region_id for loc in locations})
        }

        for loc in self._locations:
            for i in range(round(loc.capacity * INITIAL_OCCUPANCY)):
                self._admit(loc.location_id, start + timedelta(minutes=5 * i))

        # Slots are published a week ahead, so the first week is published at the start.
        for offset in range(SCHEDULE_LEAD.days):
            self._plan_slots(start + timedelta(days=offset), published_at=start)

    @property
    def clock(self) -> datetime:
        """Start of the next hour that has not been simulated yet."""
        return self._clock

    def census(self, location_id: str) -> int:
        return len(self._residents[location_id])

    def advance(self, until: datetime) -> list[Event]:
        """Simulate every hour that starts before `until`; return events before `until`."""
        while self._clock < until:
            if self._clock.hour == 0:
                self._start_day(self._clock)
            self._simulate_hour(self._clock)
            self._clock += HOUR

        due = []
        while self._queue and self._queue[0][0] < until:
            due.append(heapq.heappop(self._queue)[2])
        return due

    def _emit(self, event: Event) -> None:
        heapq.heappush(self._queue, (event.occurred_at, next(self._seq), event))

    def _next_staff_id(self) -> str:
        return f"STF-{next(self._staff_ids):04d}"

    def _event_id(self) -> uuid.UUID:
        return uuid.UUID(int=self._rng.getrandbits(128), version=4)

    def _pick(self, options: tuple[list[str], list[int]]) -> str:
        values, weights = options
        return self._rng.choices(values, weights)[0]

    def _has_room(self, location_id: str) -> bool:
        return self.census(location_id) < self._by_id[location_id].capacity

    def _simulate_hour(self, hour: datetime) -> None:
        # Draw everything that might happen this hour first, then apply it in time order,
        # re-checking the rules at that moment. An earlier admission can fill the place a
        # later one wanted, and an earlier discharge cancels that resident's later events.
        actions: list[_Action] = []

        def at(resident_id: str | None = None) -> datetime:
            # The first residents arrive during the first hour, so nothing may happen to
            # them before they are there.
            moment = hour + timedelta(seconds=self._rng.randrange(3600))
            if resident_id is not None:
                moment = max(moment, self._arrived_at[resident_id] + timedelta(minutes=1))
            return moment

        for loc in self._locations:
            for resident_id in sorted(self._residents[loc.location_id]):
                roll = self._rng.random()
                if roll < DISCHARGE_RATE / 24:
                    actions.append(
                        _Action(at(resident_id), "discharge", loc.location_id, resident_id)
                    )
                elif roll < (DISCHARGE_RATE + TRANSFER_RATE) / 24:
                    actions.append(
                        _Action(at(resident_id), "transfer", loc.location_id, resident_id)
                    )
                if self._rng.random() < INCIDENT_RATE / 24:
                    actions.append(
                        _Action(at(resident_id), "incident", loc.location_id, resident_id)
                    )
            for _ in range(loc.capacity - self.census(loc.location_id)):
                if self._rng.random() < ADMIT_RATE_PER_VACANT_BED / 24:
                    actions.append(_Action(at(), "admit", loc.location_id))

        for action in sorted(actions, key=lambda a: a.at):
            if action.kind == "admit":
                if self._has_room(action.location_id):
                    self._admit(action.location_id, action.at)
            elif action.resident_id in self._residents[action.location_id]:
                handler = {
                    "discharge": self._discharge,
                    "transfer": self._transfer,
                    "incident": self._incident,
                }[action.kind]
                handler(action.location_id, action.resident_id, action.at)

    def _admit(self, location_id: str, at: datetime) -> None:
        resident_id = f"RES-{next(self._resident_ids):05d}"
        self._residents[location_id].add(resident_id)
        self._arrived_at[resident_id] = at
        self._emit(
            ResidentAdmitted(
                event_id=self._event_id(),
                occurred_at=at,
                location_id=location_id,
                resident_id=resident_id,
            )
        )

    def _discharge(self, location_id: str, resident_id: str, at: datetime) -> None:
        self._residents[location_id].remove(resident_id)
        self._emit(
            ResidentDischarged(
                event_id=self._event_id(),
                occurred_at=at,
                location_id=location_id,
                resident_id=resident_id,
                discharge_reason=self._pick(DISCHARGE_REASONS),
            )
        )

    def _transfer(self, location_id: str, resident_id: str, at: datetime) -> None:
        region = self._by_id[location_id].region_id
        destinations = [
            loc.location_id
            for loc in self._locations
            if loc.region_id == region
            and loc.location_id != location_id
            and self._has_room(loc.location_id)
        ]
        if not destinations:
            return
        destination = self._rng.choice(destinations)
        self._residents[location_id].remove(resident_id)
        self._residents[destination].add(resident_id)
        self._arrived_at[resident_id] = at
        self._emit(
            ResidentTransferred(
                event_id=self._event_id(),
                occurred_at=at,
                location_id=location_id,
                resident_id=resident_id,
                to_location_id=destination,
            )
        )

    def _incident(self, location_id: str, resident_id: str, at: datetime) -> None:
        self._emit(
            IncidentReported(
                event_id=self._event_id(),
                occurred_at=at,
                location_id=location_id,
                incident_id=f"INC-{next(self._incident_ids):06d}",
                resident_id=resident_id,
                category=self._pick(INCIDENT_CATEGORIES),
                severity=self._pick(SEVERITIES),
            )
        )

    def _start_day(self, day: datetime) -> None:
        if day.weekday() == 0 and day > self._start:
            self._report_weekly_staffing(day)
        self._plan_slots(day + SCHEDULE_LEAD, published_at=day)
        for loc in self._locations:
            self._run_direct_care_slots(loc.location_id, day)

        weekday = day.weekday()
        for loc in self._locations:
            if weekday < 5 and self.census(loc.location_id) > 0:
                pool = self._staff[loc.location_id]
                self._staff_shift(loc.location_id, pool, "HM", day + timedelta(hours=9), 8)

        # Each regional nurse visits one location per weekday, in location order.
        for region, nurse in self._nurses.items():
            sites = [loc.location_id for loc in self._locations if loc.region_id == region]
            if weekday < min(5, len(sites)) and self.census(sites[weekday]) > 0:
                self._staff_shift(sites[weekday], [nurse], "RN", day + timedelta(hours=10), 4)

    def _dsps(self, location_id: str) -> list[Staff]:
        return [s for s in self._staff[location_id] if s.role_id == "DSP"]

    def _overtime_share(self, location_id: str) -> float:
        overtime = sum(o for o, _ in self._recent_hours[location_id])
        worked = sum(w for _, w in self._recent_hours[location_id])
        return overtime / worked if worked else 0.0

    def _plan_slots(self, day: datetime, published_at: datetime) -> None:
        """Publish direct care slots for `day`, sized by today's census and roster."""
        for loc in self._locations:
            census = self.census(loc.location_id)
            rate = scheduling_rate(
                len(self._dsps(loc.location_id)), self._target_dsps[loc.location_id]
            )
            for shift_type in SHIFT_START_HOUR:
                required = required_staff(census, shift_type)
                if required == 0:
                    continue
                scheduled = sum(self._rng.random() < rate for _ in range(required))
                self._slots[(loc.location_id, day.date(), shift_type)] = _Slot(required, scheduled)
                self._emit(
                    ShiftScheduled(
                        event_id=self._event_id(),
                        occurred_at=published_at,
                        location_id=loc.location_id,
                        shift_date=day.date(),
                        shift_type=shift_type,
                        required_staff=required,
                        scheduled_staff=scheduled,
                    )
                )

    def _run_direct_care_slots(self, location_id: str, day: datetime) -> None:
        day_overtime = day_worked = 0.0
        for shift_type, hour in SHIFT_START_HOUR.items():
            slot = self._slots.pop((location_id, day.date(), shift_type), None)
            if slot is not None:
                start = day + timedelta(hours=hour)
                overtime, worked = self._run_slot(location_id, shift_type, start, slot)
                day_overtime += overtime
                day_worked += worked
        self._recent_hours[location_id].append((day_overtime, day_worked))

    def _run_slot(
        self, location_id: str, shift_type: str, start: datetime, slot: _Slot
    ) -> tuple[float, float]:
        """Work one slot and report how it went. Returns (overtime hours, worked hours)."""
        day = start.date()
        scheduled_end = start + timedelta(hours=SHIFT_HOURS)
        overtime_share = self._overtime_share(location_id)
        available = [s for s in self._dsps(location_id) if s.available_at <= start]
        assigned = self._rng.sample(available, min(slot.scheduled, len(available)))
        # Someone on the schedule who can no longer work it (they left, or are still
        # resting) is a call-out from the location's point of view.
        call_outs = slot.scheduled - len(assigned)
        spans: list[tuple[datetime, datetime]] = []
        overtime_hours = 0.0
        for staff in assigned:
            new_hire = staff.hired_at is not None and start - staff.hired_at < timedelta(
                days=NEW_HIRE_DAYS
            )
            p = call_out_probability(day, shift_type, self._holidays, overtime_share, new_hire)
            if self._rng.random() < p:
                call_outs += 1
                continue
            actual_start, actual_end = self._work_shift(
                location_id, staff, "DSP", shift_type, start
            )
            spans.append((actual_start, actual_end))
            overtime_hours += max(0.0, (actual_end - scheduled_end).total_seconds() / 3600)

        gap = slot.required - len(spans)
        overtime_staff = 0
        for _ in range(gap):
            off_duty = [s for s in self._dsps(location_id) if s.available_at <= start]
            if off_duty and self._rng.random() < OVERTIME_COVER_CHANCE[shift_type]:
                staff = self._rng.choice(off_duty)
                spans.append(self._work_shift(location_id, staff, "DSP", shift_type, start))
                overtime_staff += 1
                overtime_hours += SHIFT_HOURS

        hard = is_hard_shift(day, shift_type, self._holidays)
        chance = AGENCY_CHANCE_HARD_SHIFT if hard else AGENCY_CHANCE
        agency = 0
        for _ in range(gap - overtime_staff):
            if self._rng.random() < chance:
                spans.append(self._work_shift(location_id, None, "DSP", shift_type, start))
                agency += 1

        worked_hours = sum((end - begin).total_seconds() / 3600 for begin, end in spans)
        self._emit(
            ShiftStaffingClosed(
                event_id=self._event_id(),
                occurred_at=scheduled_end + timedelta(minutes=30),
                location_id=location_id,
                shift_date=day,
                shift_type=shift_type,
                required_staff=slot.required,
                scheduled_staff=slot.scheduled,
                call_outs=call_outs,
                overtime_staff=overtime_staff,
                agency_staff=agency,
                worked_staff=len(spans),
                worked_hours=round(worked_hours, 2),
                overtime_hours=round(overtime_hours, 2),
            )
        )
        return overtime_hours, worked_hours

    def _report_weekly_staffing(self, day: datetime) -> None:
        """Apply the past week's separations and hires, then report the position."""
        for loc in self._locations:
            location_id = loc.location_id
            p_leave = separation_probability(
                self._turnover[location_id], self._overtime_share(location_id)
            )
            leaving = [s for s in self._dsps(location_id) if self._rng.random() < p_leave]
            for staff in leaving:
                self._staff[location_id].remove(staff)

            open_positions = self._target_dsps[location_id] - len(self._dsps(location_id))
            hires = sum(self._rng.random() < WEEKLY_HIRE_CHANCE for _ in range(open_positions))
            for _ in range(hires):
                self._staff[location_id].append(
                    Staff(self._next_staff_id(), "DSP", available_at=day, hired_at=day)
                )

            headcount = len(self._dsps(location_id))
            self._emit(
                LocationStaffingReported(
                    event_id=self._event_id(),
                    occurred_at=day,
                    location_id=location_id,
                    week_start=(day - timedelta(days=7)).date(),
                    headcount=headcount,
                    open_positions=self._target_dsps[location_id] - headcount,
                    new_hires=hires,
                    separations=len(leaving),
                )
            )

    def _staff_shift(
        self,
        location_id: str,
        pool: list[Staff],
        role_id: str,
        scheduled_start: datetime,
        hours: int,
    ) -> None:
        available = [s for s in pool if s.role_id == role_id and s.available_at <= scheduled_start]
        if available:
            staff = self._rng.choice(available)
            self._work_shift(location_id, staff, role_id, "day", scheduled_start, hours)

    def _work_shift(
        self,
        location_id: str,
        staff: Staff | None,
        role_id: str,
        shift_type: str,
        scheduled_start: datetime,
        hours: int = SHIFT_HOURS,
    ) -> tuple[datetime, datetime]:
        """Work a shift and return its actual start and end.

        staff is None for an agency worker, who gets a one-off ID.
        """
        scheduled_end = scheduled_start + timedelta(hours=hours)
        actual_start = scheduled_start + timedelta(minutes=self._rng.randint(-10, 20))
        if self._rng.random() < 0.05:
            actual_end = scheduled_end - timedelta(minutes=self._rng.randint(60, 180))
        else:
            actual_end = scheduled_end + timedelta(minutes=self._rng.randint(-15, 45))
        actual_end = max(actual_end, actual_start + timedelta(minutes=30))
        if staff is not None:
            staff.available_at = actual_end + MIN_REST
        staff_id = staff.staff_id if staff else f"AGY-{next(self._agency_ids):05d}"

        shift_id = f"SHF-{next(self._shift_ids):06d}"
        common = {"location_id": location_id, "shift_id": shift_id, "staff_id": staff_id}
        self._emit(
            ShiftStarted(
                event_id=self._event_id(),
                occurred_at=actual_start,
                role_id=role_id,
                scheduled_start=scheduled_start,
                scheduled_end=scheduled_end,
                shift_type=shift_type,
                **common,
            )
        )
        self._emit(
            ShiftEnded(event_id=self._event_id(), occurred_at=actual_end, role_id=role_id, **common)
        )
        return actual_start, actual_end
