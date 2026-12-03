"""Shift and location staffing risk over HTTP.

uvicorn ops_platform.api.app:app

Reads the saved model and the serving snapshot that `python -m ops_platform.risk score`
writes; it never connects to the warehouse.
"""

import logging
from collections.abc import Iterator
from typing import Annotated

import duckdb
import pandas as pd
from fastapi import Depends, FastAPI, HTTPException

from ops_platform.api.schemas import LocationRisk, ShiftRisk, WeekRequest, WeekResponse
from ops_platform.risk import location
from ops_platform.risk.bundle import LATEST, ModelBundle, load_latest
from ops_platform.risk.config import RiskSettings
from ops_platform.risk.explain import top_reasons

log = logging.getLogger(__name__)

app = FastAPI(title="Staffing risk", version="1")
_models: dict[str, ModelBundle] = {}


def settings() -> RiskSettings:
    return RiskSettings.from_env()


def model(config: Annotated[RiskSettings, Depends(settings)]) -> ModelBundle:
    pointer = config.model_dir / LATEST
    if not pointer.exists():
        raise HTTPException(503, "No model has been trained yet")
    # Keyed by version, so a retrained model is picked up without a restart.
    version = pointer.read_text().strip()
    if version not in _models:
        bundle = load_latest(config.model_dir)
        _models.clear()
        _models[version] = bundle
    return _models[version]


def snapshot(
    config: Annotated[RiskSettings, Depends(settings)],
) -> Iterator[duckdb.DuckDBPyConnection]:
    if not config.serving_path.exists():
        raise HTTPException(503, "No serving snapshot yet: run the score step")
    con = duckdb.connect(str(config.serving_path), read_only=True)
    try:
        yield con
    finally:
        con.close()


Snapshot = Annotated[duckdb.DuckDBPyConnection, Depends(snapshot)]


def _known_location(con: duckdb.DuckDBPyConnection, location_id: str) -> None:
    found = con.execute("select 1 from locations where location_id = ?", [location_id]).fetchone()
    if found is None:
        raise HTTPException(404, f"Unknown location {location_id}")


def build_features(request: WeekRequest, history: pd.DataFrame, holidays: set) -> pd.DataFrame:
    """The model's inputs for planned shifts, built as feat_shift_risk builds them."""
    rows = []
    for shift in request.shifts:
        day = shift.shift_date
        rows.append(
            {
                "location_id": request.location_id,
                "shift_date": day,
                "shift_type": shift.shift_type,
                "required_staff": shift.required_staff,
                "scheduled_staff": shift.scheduled_staff,
                "schedule_gap": shift.required_staff - shift.scheduled_staff,
                "day_of_week": day.isoweekday(),
                "is_weekend": day.isoweekday() >= 6,
                "is_holiday": day in holidays,
                "month": day.month,
                "is_winter": day.month in (12, 1, 2),
            }
        )
    frame = pd.DataFrame(rows)
    return frame.merge(history.drop(columns="location_id"), on="shift_type", how="left")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/shift-risk/week", response_model=WeekResponse)
def shift_risk_week(
    request: WeekRequest,
    bundle: Annotated[ModelBundle, Depends(model)],
    con: Snapshot,
) -> WeekResponse:
    _known_location(con, request.location_id)
    history = con.execute("select * from history where location_id = ?", [request.location_id]).df()
    holidays = {d for (d,) in con.execute("select holiday_date from holidays").fetchall()}
    frame = build_features(request, history, holidays)

    probability = bundle.predict(frame)
    reasons = top_reasons(bundle, frame)
    shifts = [
        ShiftRisk(
            shift_date=row.shift_date,
            shift_type=row.shift_type,
            probability=round(float(p), 4),
            is_alert=bool(p >= bundle.threshold),
            top_reasons=r,
        )
        for row, p, r in zip(frame.itertuples(), probability, reasons, strict=True)
    ]
    return WeekResponse(
        location_id=request.location_id,
        model_version=bundle.version,
        alert_threshold=round(bundle.threshold, 4),
        history_as_of=history["as_of_date"].iloc[0],
        shifts=shifts,
    )


@app.get("/locations/{location_id}/risk", response_model=LocationRisk)
def location_risk(location_id: str, con: Snapshot) -> LocationRisk:
    _known_location(con, location_id)
    rows = con.execute("select * from location_risk where location_id = ?", [location_id]).df()
    if rows.empty:
        raise HTTPException(404, f"No weekly risk yet for {location_id}")
    row = rows.iloc[0]
    signals = {
        name: None if pd.isna(row[f"{name}_z"]) else round(float(row[f"{name}_z"]), 3)
        for name in location.SIGNALS
    }
    return LocationRisk(
        location_id=location_id,
        week_start=row["week_start"],
        risk_score=round(float(row["risk_score"]), 3),
        is_elevated=bool(row["is_elevated"]),
        top_signals=[s for s in str(row["top_signals"]).split("; ") if s],
        signals=signals,
        method_version=row["model_version"],
        scored_at=row["scored_at"],
    )
