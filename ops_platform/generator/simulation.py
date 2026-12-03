"""Simulates sites one hour at a time and emits the events that result.

All randomness comes from one seeded random.Random, including event IDs, so a seed and a
start time always produce the same events. Backfill and continuous mode both go through
advance(), which simulates whole hours in order, so splitting a run into several
advance() calls does not change what is produced.
"""

import heapq
import itertools
import math
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from ops_platform.events import (
    Event,
    IncidentReported,
    ResidentAdmitted,
    ResidentDischarged,
    ResidentTransferred,
    ShiftEnded,
    ShiftStarted,
)
from ops_platform.reference import Location

HOUR = timedelta(hours=1)
MIN_REST = timedelta(hours=8)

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


@dataclass(frozen=True)
class _Action:
    at: datetime
    kind: str
    location_id: str
    resident_id: str | None = None


class Simulation:
    def __init__(self, locations: list[Location], seed: int, start: datetime) -> None:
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
        self._clock = start
        self._queue: list[tuple[datetime, int, Event]] = []
        self._seq = itertools.count()
        self._resident_ids = itertools.count(1)
        self._shift_ids = itertools.count(1)
        self._incident_ids = itertools.count(1)

        staff_ids = itertools.count(1)

        def hire(role_id: str) -> Staff:
            return Staff(f"STF-{next(staff_ids):04d}", role_id, available_at=start)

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
                self._schedule_shifts(self._clock)
            self._simulate_hour(self._clock)
            self._clock += HOUR

        due = []
        while self._queue and self._queue[0][0] < until:
            due.append(heapq.heappop(self._queue)[2])
        return due

    def _emit(self, event: Event) -> None:
        heapq.heappush(self._queue, (event.occurred_at, next(self._seq), event))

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

        def at() -> datetime:
            return hour + timedelta(seconds=self._rng.randrange(3600))

        for loc in self._locations:
            for resident_id in sorted(self._residents[loc.location_id]):
                roll = self._rng.random()
                if roll < DISCHARGE_RATE / 24:
                    actions.append(_Action(at(), "discharge", loc.location_id, resident_id))
                elif roll < (DISCHARGE_RATE + TRANSFER_RATE) / 24:
                    actions.append(_Action(at(), "transfer", loc.location_id, resident_id))
                if self._rng.random() < INCIDENT_RATE / 24:
                    actions.append(_Action(at(), "incident", loc.location_id, resident_id))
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

    def _schedule_shifts(self, day: datetime) -> None:
        """Plan one day of shifts, sized by each location's census at midnight."""
        weekday = day.weekday()
        for loc in self._locations:
            census = self.census(loc.location_id)
            if census == 0:
                continue
            pool = self._staff[loc.location_id]
            awake = math.ceil(census / 3)
            self._staff_shift(loc.location_id, pool, "DSP", day + timedelta(hours=7), 8, awake)
            self._staff_shift(loc.location_id, pool, "DSP", day + timedelta(hours=15), 8, awake)
            overnight = math.ceil(census / 5)
            self._staff_shift(loc.location_id, pool, "DSP", day + timedelta(hours=23), 8, overnight)
            if weekday < 5:
                self._staff_shift(loc.location_id, pool, "HM", day + timedelta(hours=9), 8, 1)

        # Each regional nurse visits one location per weekday, in location order.
        for region, nurse in self._nurses.items():
            sites = [loc.location_id for loc in self._locations if loc.region_id == region]
            if weekday < min(5, len(sites)) and self.census(sites[weekday]) > 0:
                self._staff_shift(sites[weekday], [nurse], "RN", day + timedelta(hours=10), 4, 1)

    def _staff_shift(
        self,
        location_id: str,
        pool: list[Staff],
        role_id: str,
        scheduled_start: datetime,
        hours: int,
        needed: int,
    ) -> None:
        available = [s for s in pool if s.role_id == role_id and s.available_at <= scheduled_start]
        scheduled_end = scheduled_start + timedelta(hours=hours)
        for staff in self._rng.sample(available, min(needed, len(available))):
            actual_start = scheduled_start + timedelta(minutes=self._rng.randint(-10, 20))
            if self._rng.random() < 0.05:
                actual_end = scheduled_end - timedelta(minutes=self._rng.randint(60, 180))
            else:
                actual_end = scheduled_end + timedelta(minutes=self._rng.randint(-15, 45))
            actual_end = max(actual_end, actual_start + timedelta(minutes=30))
            staff.available_at = actual_end + MIN_REST

            shift_id = f"SHF-{next(self._shift_ids):06d}"
            self._emit(
                ShiftStarted(
                    event_id=self._event_id(),
                    occurred_at=actual_start,
                    location_id=location_id,
                    shift_id=shift_id,
                    staff_id=staff.staff_id,
                    role_id=role_id,
                    scheduled_start=scheduled_start,
                    scheduled_end=scheduled_end,
                )
            )
            self._emit(
                ShiftEnded(
                    event_id=self._event_id(),
                    occurred_at=actual_end,
                    location_id=location_id,
                    shift_id=shift_id,
                    staff_id=staff.staff_id,
                    role_id=role_id,
                )
            )
