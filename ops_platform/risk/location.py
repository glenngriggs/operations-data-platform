"""Weekly location risk from rolling z-scores of staffing signals.

Each signal is the location's rate over the last 4 weeks, compared with the network's
weekly rates over the 12 weeks before. Four weeks smooth out one bad week, and a
network baseline flags a location that is persistently worse than the rest, which a
location's own history would treat as normal. The score is the mean of the positive
z-scores: 1 means the signals are on average one standard deviation worse than usual.
"""

import numpy as np
import pandas as pd

from ops_platform.loader.warehouse import Warehouse

METHOD_VERSION = "zscore-v1"
RECENT_WEEKS = 4
BASELINE_WEEKS = 12
MIN_BASELINE_WEEKS = 6
ELEVATED = 1.0
# Below this spread a z-score mostly measures noise in a near-constant signal.
MIN_STD = 0.01

SIGNALS = {
    "call_out_rate": ("call_outs", "scheduled_staff"),
    "understaffed_rate": ("understaffed_slots", "closed_slots"),
    "agency_share": ("agency_staff", "worked_staff"),
    "overtime_share": ("overtime_hours", "worked_hours"),
    "turnover_rate": ("separations", "starting_headcount"),
    "open_position_rate": ("open_positions", "target_headcount"),
}


def load_weekly(warehouse: Warehouse) -> pd.DataFrame:
    frame = warehouse.read_frame(
        "select * from marts.fct_location_staffing_weekly order by location_id, week_start"
    )
    frame["week_start"] = pd.to_datetime(frame["week_start"])
    return frame


def score(weekly: pd.DataFrame) -> pd.DataFrame:
    weekly = weekly.sort_values(["location_id", "week_start"]).reset_index(drop=True)
    weekly["target_headcount"] = weekly["headcount"] + weekly["open_positions"]
    by_location = weekly.groupby("location_id")
    out = weekly[["location_id", "week_start"]].copy()

    for signal, (numerator, denominator) in SIGNALS.items():
        recent = _rolling_sum(by_location[numerator]) / _rolling_sum(
            by_location[denominator]
        ).replace(0, np.nan)
        out[signal] = recent

        weekly_rate = weekly[numerator] / weekly[denominator].replace(0, np.nan)
        network = weekly_rate.groupby(weekly["week_start"])
        # shift(1): the week being scored is not part of its own baseline.
        mean = network.mean().shift(1).rolling(BASELINE_WEEKS, MIN_BASELINE_WEEKS).mean()
        std = network.std().shift(1).rolling(BASELINE_WEEKS, MIN_BASELINE_WEEKS).mean()
        baseline_mean = weekly["week_start"].map(mean)
        baseline_std = weekly["week_start"].map(std).clip(lower=MIN_STD)
        out[f"{signal}_z"] = (recent - baseline_mean) / baseline_std

    z = out[Z_COLUMNS]
    out["risk_score"] = z.clip(lower=0).mean(axis=1).where(z.notna().all(axis=1))
    out["is_elevated"] = out["risk_score"] >= ELEVATED
    out["top_signals"] = [_top_signals(row) for row in z.itertuples(index=False)]
    return out[out["risk_score"].notna()].reset_index(drop=True)


def _rolling_sum(grouped: pd.core.groupby.SeriesGroupBy) -> pd.Series:
    return grouped.transform(lambda s: s.rolling(RECENT_WEEKS, min_periods=1).sum())


def _top_signals(z_row: tuple, n: int = 2) -> str:
    named = zip(SIGNALS, z_row, strict=True)
    worst = sorted((pair for pair in named if pair[1] >= 1), key=lambda pair: -pair[1])[:n]
    return "; ".join(f"{name.replace('_', ' ')} z={z:.1f}" for name, z in worst)


Z_COLUMNS = [f"{signal}_z" for signal in SIGNALS]
