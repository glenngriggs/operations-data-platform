"""Staffing effects with a known direction, so a model trained on the data can be checked.

Every effect here raises the chance that a shift ends up short. docs/data.md lists them
with their sizes.
"""

import math
from datetime import date

SHIFT_START_HOUR = {"day": 7, "evening": 15, "overnight": 23}
SHIFT_HOURS = 8

BASE_CALL_OUT = 0.04
SHIFT_TYPE_CALL_OUT = {"day": 1.0, "evening": 1.2, "overnight": 2.2}
WEEKEND_CALL_OUT = 1.35
HOLIDAY_CALL_OUT = 1.8
WINTER_CALL_OUT = 0.9
OVERTIME_CALL_OUT = 4.0
NEW_HIRE_CALL_OUT = 1.3
NEW_HIRE_DAYS = 56

# Chance that a gap is covered by one of the location's own staff working extra hours.
# Fewer people will take an overnight shift at short notice.
OVERTIME_COVER_CHANCE = {"day": 0.45, "evening": 0.45, "overnight": 0.25}
AGENCY_CHANCE = 0.55
AGENCY_CHANCE_HARD_SHIFT = 0.35

OVERTIME_TURNOVER = 4.0
WEEKLY_HIRE_CHANCE = 0.2


def required_staff(census: int, shift_type: str) -> int:
    if census == 0:
        return 0
    return math.ceil(census / (5 if shift_type == "overnight" else 3))


def winter_intensity(day: date) -> float:
    """0 in summer, 1 in mid-January: the shape of a seasonal illness wave."""
    angle = 2 * math.pi * (day.timetuple().tm_yday - 15) / 365
    return max(0.0, math.cos(angle)) ** 2


def is_hard_shift(day: date, shift_type: str, holidays: set[date]) -> bool:
    return shift_type == "overnight" or day.weekday() >= 5 or day in holidays


def call_out_probability(
    day: date,
    shift_type: str,
    holidays: set[date],
    overtime_share: float,
    new_hire: bool,
) -> float:
    p = BASE_CALL_OUT * SHIFT_TYPE_CALL_OUT[shift_type]
    if day.weekday() >= 5:
        p *= WEEKEND_CALL_OUT
    if day in holidays:
        p *= HOLIDAY_CALL_OUT
    p *= 1 + WINTER_CALL_OUT * winter_intensity(day)
    p *= 1 + OVERTIME_CALL_OUT * overtime_share
    if new_hire:
        p *= NEW_HIRE_CALL_OUT
    return min(p, 0.6)


def scheduling_rate(headcount: int, target_headcount: int) -> float:
    """Share of required positions the scheduler can fill from the roster.

    The target keeps some slack, so a location is only short when it has lost more than
    15 percent of its target headcount.
    """
    return min(1.0, headcount / (0.85 * target_headcount))


def separation_probability(base_rate: float, overtime_share: float) -> float:
    return min(0.5, base_rate * (1 + OVERTIME_TURNOVER * overtime_share))
