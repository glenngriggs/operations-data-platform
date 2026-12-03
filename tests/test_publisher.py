import json
from datetime import UTC, datetime, timedelta

from ops_platform.generator.publisher import publish
from ops_platform.generator.simulation import Simulation
from ops_platform.reference import load_locations


class FakeProducer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes, bytes]] = []

    def produce(self, topic, key, value, on_delivery):
        self.sent.append((topic, key, value))

    def poll(self, timeout):
        return 0

    def flush(self, timeout):
        return 0


def test_events_are_keyed_by_location_and_routed_by_family():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    events = Simulation(load_locations(), seed=3, start=start).advance(start + timedelta(days=5))
    producer = FakeProducer()

    assert publish(producer, events) == len(events)

    topics = {
        "resident_admitted": "ops.residents",
        "shift_started": "ops.shifts",
        "shift_scheduled": "ops.staffing",
        "location_staffing_reported": "ops.staffing",
    }
    for topic, key, value in producer.sent:
        body = json.loads(value)
        assert key.decode() == body["location_id"]
        assert topic == topics.get(body["event_type"], topic)
    assert {t for t, _, _ in producer.sent} >= {"ops.residents", "ops.shifts", "ops.staffing"}
