"""Backfill, dbt build, train a small model, score, and serve: the whole staffing risk path."""

from datetime import UTC, datetime, timedelta

import duckdb
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from ops_platform.api.app import app, build_features
from ops_platform.api.schemas import WeekRequest
from ops_platform.generator.simulation import Simulation
from ops_platform.loader.warehouse import DuckDBWarehouse
from ops_platform.reference import load_holidays, load_locations
from ops_platform.risk import report, score
from ops_platform.risk.config import RiskSettings
from ops_platform.risk.dataset import prepare
from ops_platform.risk.train import train
from tests.warehouse import DBT, dbt, load

START = datetime(2026, 1, 5, tzinfo=UTC)
DAYS = 150

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(DBT is None, reason="dbt is not installed"),
]


@pytest.fixture(scope="module")
def scored(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("risk")
    path = tmp_path / "ops.duckdb"
    sim = Simulation(load_locations(), seed=11, start=START, holidays=load_holidays())
    load(path, sim.advance(START + timedelta(days=DAYS)))
    dbt(path, tmp_path, "build")

    with pytest.MonkeyPatch.context() as env:
        env.setenv("MODEL_DIR", str(tmp_path / "models"))
        env.setenv("MLFLOW_TRACKING_URI", f"file:{tmp_path / 'mlruns'}")
        env.setenv("SERVING_PATH", str(tmp_path / "serving.duckdb"))
        settings = RiskSettings.from_env()

    warehouse = DuckDBWarehouse(str(path))
    now = (START + timedelta(days=DAYS)).replace(tzinfo=None)
    try:
        bundle = train(warehouse, settings)
        scored_slots = score.score_shifts(warehouse, bundle, now)
        score.score_locations(warehouse, now)
        score.export_serving(warehouse, settings.serving_path)
        report.write(warehouse, bundle, tmp_path / "report.html", now)
    finally:
        warehouse.close()
    dbt(path, tmp_path, "test", "--select", "source:ml")
    return path, settings, bundle, scored_slots, tmp_path


def test_scores_are_written_for_every_upcoming_slot(scored):
    path, _, bundle, scored_slots, _ = scored
    con = duckdb.connect(str(path), read_only=True)
    upcoming = con.execute(
        "select count(*) from marts.fct_shift_staffing where not is_closed"
    ).fetchone()[0]
    versions = con.execute("select distinct model_version, scored_at from ml.shift_risk").fetchall()
    weeks = con.execute("select count(*) from ml.location_risk_weekly").fetchone()[0]
    assert scored_slots == upcoming > 0
    assert versions == [(bundle.version, datetime(2026, 6, 4))]
    assert weeks > 0


def test_the_model_is_saved_with_a_version_and_tracked(scored):
    _, settings, bundle, _, tmp_path = scored
    assert (settings.model_dir / "LATEST").read_text().strip() == bundle.version
    assert (settings.model_dir / f"staffing-risk-{bundle.version}.joblib").exists()
    assert any((tmp_path / "mlruns").rglob("reliability.png"))
    assert "Staffing risk report" in (tmp_path / "report.html").read_text()
    assert 0 < bundle.threshold < 1
    assert set(bundle.backtest["shift_date"]) and bundle.metrics["chosen_test_brier"] < 0.25


def test_api_builds_the_same_features_as_dbt(scored):
    path, settings, _, _, _ = scored
    con = duckdb.connect(str(path), read_only=True)
    # Slots published on the last history date: dbt's features for them use the same
    # history the serving snapshot holds.
    dbt_rows = con.execute(
        "select * from features.feat_shift_risk where cast(prediction_time as date) ="
        " (select max(as_of_date) from features.feat_location_history)"
    ).df()
    serving = duckdb.connect(str(settings.serving_path), read_only=True)
    holidays = {d for (d,) in serving.execute("select holiday_date from holidays").fetchall()}
    assert len(dbt_rows) == 3 * len(load_locations())

    for location_id, rows in dbt_rows.groupby("location_id"):
        rows = rows.sort_values("shift_type").reset_index(drop=True)
        day = rows["shift_date"].iloc[0]
        request = WeekRequest(
            location_id=location_id,
            week_start=day - timedelta(days=day.weekday()),
            shifts=rows[["shift_date", "shift_type", "required_staff", "scheduled_staff"]].to_dict(
                "records"
            ),
        )
        history = serving.execute("select * from history where location_id = ?", [location_id]).df()
        api = build_features(request, history, holidays).sort_values("shift_type")
        pd.testing.assert_frame_equal(
            prepare(api.reset_index(drop=True)), prepare(rows), check_dtype=False
        )


def test_api_scores_a_week_and_returns_location_risk(scored, monkeypatch):
    _, settings, bundle, _, _ = scored
    monkeypatch.setenv("MODEL_DIR", str(settings.model_dir))
    monkeypatch.setenv("SERVING_PATH", str(settings.serving_path))
    client = TestClient(app)
    monday = (START + timedelta(days=DAYS + 7)).date()
    monday -= timedelta(days=monday.weekday())
    shifts = [
        {
            "shift_date": (monday + timedelta(days=d)).isoformat(),
            "shift_type": t,
            "required_staff": 2,
            "scheduled_staff": 2 if d % 3 else 1,
        }
        for d in range(7)
        for t in ("day", "evening", "overnight")
    ]
    response = client.post(
        "/shift-risk/week",
        json={"location_id": "LOC-NE-01", "week_start": monday.isoformat(), "shifts": shifts},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["model_version"] == bundle.version
    assert len(body["shifts"]) == 21
    for shift in body["shifts"]:
        assert 0 <= shift["probability"] <= 1
        assert shift["is_alert"] == (shift["probability"] >= body["alert_threshold"])
        assert len(shift["top_reasons"]) <= 3
    gap = [s for s in body["shifts"] if s["shift_date"] == monday.isoformat()]
    assert all("positions not scheduled 1" in s["top_reasons"] for s in gap)

    risk = client.get("/locations/LOC-NE-01/risk")
    assert risk.status_code == 200
    assert set(risk.json()["signals"]) >= {"call_out_rate", "open_position_rate"}
    assert client.get("/locations/LOC-XX-99/risk").status_code == 404
    unknown = {"location_id": "LOC-XX-99", "week_start": monday.isoformat(), "shifts": shifts[:1]}
    assert client.post("/shift-risk/week", json=unknown).status_code == 404
