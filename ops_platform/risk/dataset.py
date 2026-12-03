"""The training and scoring frame, and the time-based split."""

from dataclasses import dataclass
from datetime import date

import pandas as pd

from ops_platform.loader.warehouse import Warehouse

KEYS = ["location_id", "shift_date", "shift_type"]
LABEL = "is_understaffed"
SHIFT_TYPES = ["day", "evening", "overnight"]
NUMERIC = [
    "required_staff",
    "scheduled_staff",
    "schedule_gap",
    "call_out_rate_28d",
    "understaffed_rate_28d",
    "agency_share_28d",
    "overtime_share_14d",
    "type_understaffed_rate_56d",
    "open_positions",
    "open_position_rate",
    "turnover_rate_28d",
    "day_of_week",
    "month",
]
FLAGS = ["is_weekend", "is_holiday", "is_winter"]
FEATURES = NUMERIC + FLAGS + [f"shift_type_{t}" for t in SHIFT_TYPES]
# The longest history window. Slots published before the data is this old have
# rates over a few days, not the full window, and would teach the model wrong values.
WARM_UP_DAYS = 56


def load_slots(warehouse: Warehouse, closed: bool) -> pd.DataFrame:
    frame = warehouse.read_frame(
        "select * from features.feat_shift_risk"
        f" where is_closed = {'true' if closed else 'false'}"
        " order by shift_date, location_id, shift_type"
    )
    frame["shift_date"] = pd.to_datetime(frame["shift_date"]).dt.date
    return frame


def drop_warm_up(frame: pd.DataFrame) -> pd.DataFrame:
    start = frame["prediction_time"].min() + pd.Timedelta(days=WARM_UP_DAYS)
    return frame[frame["prediction_time"] >= start]


def prepare(frame: pd.DataFrame) -> pd.DataFrame:
    """Model inputs in a fixed column order. Missing history stays NaN."""
    X = frame[NUMERIC + FLAGS].astype(float)
    for shift_type in SHIFT_TYPES:
        X[f"shift_type_{shift_type}"] = (frame["shift_type"] == shift_type).astype(float)
    return X[FEATURES]


@dataclass(frozen=True)
class Split:
    train: pd.DataFrame
    validation: pd.DataFrame
    test: pd.DataFrame
    validation_start: date
    test_start: date


def split_by_date(
    frame: pd.DataFrame, newer_share: float
) -> tuple[pd.DataFrame, pd.DataFrame, date]:
    """Older and newer parts by shift date, the newer holding about newer_share of days.

    Every slot on a date lands in the same part, so no day is split across two parts.
    """
    days = sorted(frame["shift_date"].unique())
    if len(days) < 30:
        raise ValueError(f"need at least 30 days of closed slots to split, got {len(days)}")
    start = days[int(len(days) * (1 - newer_share))]
    return frame[frame["shift_date"] < start], frame[frame["shift_date"] >= start], start


def time_split(
    frame: pd.DataFrame, validation_share: float = 0.15, test_share: float = 0.2
) -> Split:
    """Oldest days train, then validation, newest days test."""
    rest, test, test_start = split_by_date(frame, test_share)
    train, validation, validation_start = split_by_date(rest, validation_share / (1 - test_share))
    return Split(train, validation, test, validation_start, test_start)
