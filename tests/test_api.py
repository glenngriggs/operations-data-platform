from datetime import date

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ops_platform.api.app import app, model, snapshot
from ops_platform.api.schemas import WeekRequest

MONDAY = date(2026, 12, 7)


def week(**changes) -> dict:
    body = {
        "location_id": "LOC-NE-01",
        "week_start": MONDAY.isoformat(),
        "shifts": [
            {
                "shift_date": "2026-12-07",
                "shift_type": "day",
                "required_staff": 2,
                "scheduled_staff": 2,
            },
            {
                "shift_date": "2026-12-13",
                "shift_type": "overnight",
                "required_staff": 1,
                "scheduled_staff": 0,
            },
        ],
    }
    return body | changes


def shift(**changes) -> dict:
    return {
        "shift_date": "2026-12-08",
        "shift_type": "evening",
        "required_staff": 2,
        "scheduled_staff": 1,
    } | changes


def test_a_valid_week_parses():
    assert len(WeekRequest.model_validate(week()).shifts) == 2


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (week(week_start="2026-12-08"), "must be a Monday"),
        (week(shifts=[shift(shift_date="2026-12-14")]), "outside the week"),
        (week(shifts=[shift(shift_date="2026-12-06")]), "outside the week"),
        (week(shifts=[shift(), shift()]), "more than once"),
        (week(shifts=[shift(scheduled_staff=3)]), "cannot be more than required_staff"),
        (week(shifts=[shift(shift_type="night")]), "day', 'evening' or 'overnight'"),
        (week(shifts=[shift(required_staff=0)]), "greater than or equal to 1"),
        (week(shifts=[shift(scheduled_staff=-1)]), "greater than or equal to 0"),
        (week(shifts=[]), "at least 1 item"),
        (week(location_id=""), "at least 1 character"),
    ],
)
def test_invalid_weeks_are_rejected(body, message):
    with pytest.raises(ValidationError, match=message):
        WeekRequest.model_validate(body)


@pytest.fixture
def client():
    # Validation runs before the model is used, so stand-ins are enough here.
    app.dependency_overrides[model] = lambda: None
    app.dependency_overrides[snapshot] = lambda: None
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_the_endpoint_answers_422_with_the_reason(client):
    response = client.post("/shift-risk/week", json=week(week_start="2026-12-08"))
    assert response.status_code == 422
    assert "must be a Monday" in response.json()["detail"][0]["msg"]


def test_missing_model_is_a_503(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_DIR", str(tmp_path / "models"))
    response = TestClient(app).post("/shift-risk/week", json=week())
    assert response.status_code == 503
