from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from ops_platform.loader.warehouse import DuckDBWarehouse
from ops_platform.risk import drift, location
from ops_platform.risk.bundle import ModelBundle
from ops_platform.risk.dataset import FEATURES, NUMERIC, prepare, time_split
from ops_platform.risk.models import PlattCalibrator, alert_threshold, fit_logistic
from ops_platform.risk.score import score_shifts

SHIFT_TYPES = ["day", "evening", "overnight"]


def slots(days: int, seed: int = 0, closed: bool = True) -> pd.DataFrame:
    """A small feature frame shaped like features.feat_shift_risk."""
    rng = np.random.default_rng(seed)
    start = date(2026, 1, 5)
    rows = []
    for d in range(days):
        day = start + timedelta(days=d)
        for location_id in ("LOC-A", "LOC-B"):
            for shift_type in SHIFT_TYPES:
                required = int(rng.integers(1, 4))
                row = {name: float(rng.random()) for name in NUMERIC}
                row |= {
                    "location_id": location_id,
                    "shift_date": day,
                    "shift_type": shift_type,
                    "prediction_time": datetime.combine(
                        day - timedelta(days=7), datetime.min.time()
                    ),
                    "region_id": "NE",
                    "capacity": 4,
                    "required_staff": required,
                    "scheduled_staff": required - int(rng.random() < 0.1),
                    "day_of_week": day.isoweekday(),
                    "month": day.month,
                    "is_weekend": day.isoweekday() >= 6,
                    "is_holiday": False,
                    "is_winter": day.month in (12, 1, 2),
                    "is_closed": closed,
                    "is_understaffed": bool(rng.random() < 0.2) if closed else None,
                }
                row["schedule_gap"] = row["required_staff"] - row["scheduled_staff"]
                rows.append(row)
    return pd.DataFrame(rows)


def tiny_bundle(version: str = "1") -> ModelBundle:
    frame = slots(60)
    X, y = prepare(frame), frame["is_understaffed"].astype(int)
    model = fit_logistic(X, y)
    raw = model.predict_proba(X)[:, 1]
    return ModelBundle(
        version=version,
        trained_at=datetime(2026, 3, 1),
        model_name="logistic_regression",
        model=model,
        calibrator=PlattCalibrator(raw, y.to_numpy()),
        threshold=alert_threshold(10, 1),
        calibration_start=date(2026, 2, 20),
        reference=X,
        backtest=pd.DataFrame(),
    )


def test_time_split_keeps_days_whole_and_in_order():
    split = time_split(slots(100))
    train, val, test = (set(p["shift_date"]) for p in (split.train, split.validation, split.test))
    assert not (train & val) and not (val & test) and not (train & test)
    assert max(train) < split.validation_start == min(val)
    assert max(val) < split.test_start == min(test)
    assert len(test) == 20 and len(val) == 15


def test_time_split_needs_enough_days():
    with pytest.raises(ValueError, match="at least 30 days"):
        time_split(slots(10))


def test_alert_threshold_balances_the_two_costs():
    threshold = alert_threshold(cost_missed=10, cost_false_alert=1)
    assert threshold == pytest.approx(1 / 11)
    # At the threshold, the expected cost of alerting equals that of not alerting.
    assert threshold * 10 == pytest.approx((1 - threshold) * 1)


def test_prepare_returns_the_model_columns_in_order():
    X = prepare(slots(2))
    assert list(X.columns) == FEATURES
    assert X[[f"shift_type_{t}" for t in SHIFT_TYPES]].sum(axis=1).eq(1).all()


def test_psi_is_near_zero_for_the_same_distribution_and_large_for_a_shift():
    rng = np.random.default_rng(1)
    reference = pd.Series(rng.normal(size=5000))
    assert drift.psi(reference, pd.Series(rng.normal(size=2000))) < 0.02
    assert drift.psi(reference, pd.Series(rng.normal(1.0, size=2000))) > 0.25
    went_missing = pd.Series(np.where(rng.random(2000) < 0.3, np.nan, rng.normal(size=2000)))
    assert drift.psi(reference, went_missing) > 0.25


def test_season_weights_match_the_recent_month_mix():
    reference = pd.Series([1] * 300 + [2] * 100 + [7] * 600)
    recent = pd.Series([1] * 10 + [2] * 30)
    weights = drift.season_weights(reference, recent)
    by_month = weights.groupby(reference).sum() / weights.sum()
    assert by_month.to_dict() == pytest.approx({1: 0.25, 2: 0.75, 7: 0.0})


def test_drift_check_retrains_when_inputs_move_or_the_model_is_old():
    bundle = tiny_bundle()
    recent = bundle.reference.copy()
    same = drift.check(bundle, recent, bundle.trained_at, 0.25, 90)
    assert not same.retrain
    moved = recent.assign(call_out_rate_28d=recent["call_out_rate_28d"] + 1)
    assert drift.check(bundle, moved, bundle.trained_at, 0.25, 90).retrain
    old = bundle.trained_at + timedelta(days=91)
    assert "days old" in drift.check(bundle, recent, old, 0.25, 90).reason
    assert drift.check(None, recent, old, 0.25, 90).retrain


def weekly(weeks: int, spike_week: int | None = None) -> pd.DataFrame:
    rows = []
    for location_id in ("LOC-A", "LOC-B", "LOC-C"):
        for w in range(weeks):
            call_outs = 60 if (location_id == "LOC-A" and w == spike_week) else 5 + w % 3
            rows.append(
                {
                    "location_id": location_id,
                    "week_start": pd.Timestamp("2026-01-05") + pd.Timedelta(weeks=w),
                    "call_outs": call_outs,
                    "scheduled_staff": 100,
                    "understaffed_slots": 1 + w % 2,
                    "closed_slots": 21,
                    "agency_staff": 2 + w % 2,
                    "worked_staff": 100,
                    "overtime_hours": 40 + w % 4,
                    "worked_hours": 800,
                    "separations": w % 2,
                    "starting_headcount": 10,
                    "open_positions": 1,
                    "headcount": 9,
                }
            )
    return pd.DataFrame(rows)


def test_location_risk_flags_a_spike_and_ignores_later_weeks():
    scored = location.score(weekly(30, spike_week=20))
    a = scored[scored["location_id"] == "LOC-A"].set_index("week_start")
    spike = pd.Timestamp("2026-01-05") + pd.Timedelta(weeks=20)
    assert a.loc[spike, "is_elevated"]
    assert "call out rate" in a.loc[spike, "top_signals"]
    assert not scored[scored["location_id"] != "LOC-A"]["is_elevated"].any()

    # Scores up to a week must not change when later weeks are added or removed.
    shorter = location.score(weekly(21, spike_week=20))
    merged = shorter.merge(scored, on=["location_id", "week_start"], suffixes=("", "_full"))
    assert len(merged) == len(shorter)
    assert np.allclose(merged["risk_score"], merged["risk_score_full"])


def test_score_shifts_writes_each_slot_once_per_model_version():
    warehouse = DuckDBWarehouse(":memory:")
    upcoming = slots(7, closed=False)
    warehouse._con.execute("create schema features")
    warehouse._con.register("upcoming", upcoming)
    warehouse._con.execute("create table features.feat_shift_risk as from upcoming")

    first = datetime(2026, 3, 2, 1)
    assert score_shifts(warehouse, tiny_bundle("1"), first) == len(upcoming)
    assert score_shifts(warehouse, tiny_bundle("1"), first + timedelta(hours=1)) == 0
    assert score_shifts(warehouse, tiny_bundle("2"), first + timedelta(hours=2)) == len(upcoming)

    rows = warehouse.read_frame("select * from ml.shift_risk")
    assert len(rows) == 2 * len(upcoming)
    assert rows.groupby("model_version")["scored_at"].nunique().to_dict() == {"1": 1, "2": 1}
    assert rows["probability"].between(0, 1).all()
    assert (rows["is_alert"] == (rows["probability"] >= 1 / 11)).all()
    assert rows["top_reasons"].str.len().gt(0).any()
