from datetime import UTC, datetime, timedelta

import pytest

from ops_platform.backfill import InMemoryMessage, to_messages
from ops_platform.generator.simulation import Simulation
from ops_platform.loader.batch import Limits, run_batch
from ops_platform.loader.warehouse import DuckDBWarehouse
from ops_platform.reference import load_locations
from tests.fakes import FakeConsumer

START = datetime(2026, 1, 1, tzinfo=UTC)
LIMITS = Limits(max_messages=1_000_000, max_seconds=60, idle_seconds=0, poll_size=200)


@pytest.fixture(scope="module")
def events():
    return Simulation(load_locations(), seed=11, start=START).advance(START + timedelta(days=3))


@pytest.fixture
def warehouse():
    wh = DuckDBWarehouse(":memory:")
    wh.ensure_tables()
    yield wh
    wh.close()


def raw_count(wh: DuckDBWarehouse, table: str) -> int:
    return wh._con.execute(f"select count(*) from raw.{table}").fetchone()[0]


def total_events(wh: DuckDBWarehouse) -> int:
    return sum(raw_count(wh, t) for t in ("resident_events", "shift_events", "incident_events"))


class FailingWarehouse:
    """Wraps a real warehouse and fails the Nth insert_events call."""

    def __init__(
        self, inner: DuckDBWarehouse, fail_on_call: int | None, log: list[str] | None = None
    ):
        self.inner, self.fail_on_call, self.calls = inner, fail_on_call, 0
        self.log = log if log is not None else []

    def ensure_tables(self) -> None:
        self.inner.ensure_tables()

    def insert_events(self, table, rows, loaded_at):
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise RuntimeError("warehouse unavailable")
        self.log.append("write")
        return self.inner.insert_events(table, rows, loaded_at)

    def insert_rejected(self, rows, loaded_at):
        self.inner.insert_rejected(rows, loaded_at)

    def close(self) -> None:
        pass


def test_loads_every_event_and_commits_the_last_offsets(events, warehouse):
    consumer = FakeConsumer(to_messages(events))

    result = run_batch(consumer, warehouse, LIMITS)

    assert result.messages == result.inserted == len(events)
    assert total_events(warehouse) == len(events)
    last = {}
    for m in consumer.messages:
        last[(m.topic(), m.partition())] = m.offset() + 1
    assert consumer.committed == last


def test_reloading_the_same_messages_adds_nothing(events, warehouse):
    messages = to_messages(events)
    run_batch(FakeConsumer(messages), warehouse, LIMITS)

    again = run_batch(FakeConsumer(messages), warehouse, LIMITS)

    assert again.messages == len(events)
    assert again.inserted == 0
    assert total_events(warehouse) == len(events)


def test_duplicate_inside_one_batch_is_stored_once(events, warehouse):
    first = to_messages(events[:1])[0]
    copy = InMemoryMessage(first.topic(), first.partition(), 1, first.key(), first.value())

    result = run_batch(FakeConsumer([first, copy]), warehouse, LIMITS)

    assert result.inserted == 1


def test_offsets_are_committed_only_after_the_write(events, warehouse):
    order: list[str] = []
    wh = FailingWarehouse(warehouse, fail_on_call=None, log=order)
    consumer = FakeConsumer(to_messages(events[:50]))
    consumer.commit = lambda **kw: order.append("commit")

    run_batch(consumer, wh, LIMITS)

    writes_since_commit = 0
    for step in order:
        if step == "write":
            writes_since_commit += 1
        else:
            assert writes_since_commit > 0, "committed offsets without writing first"
            writes_since_commit = 0
    assert order[-1] == "commit"


def test_failed_write_commits_nothing(events, warehouse):
    consumer = FakeConsumer(to_messages(events))

    with pytest.raises(RuntimeError, match="warehouse unavailable"):
        run_batch(consumer, FailingWarehouse(warehouse, fail_on_call=1), LIMITS)

    assert consumer.commit_calls == []


def test_crash_mid_run_loses_and_duplicates_nothing(events, warehouse):
    consumer = FakeConsumer(to_messages(events))
    with pytest.raises(RuntimeError):
        run_batch(consumer, FailingWarehouse(warehouse, fail_on_call=4), LIMITS)
    assert consumer.commit_calls, "earlier batches should have committed"

    consumer.restart()
    run_batch(consumer, warehouse, LIMITS)

    assert total_events(warehouse) == len(events)


def test_invalid_messages_are_set_aside_and_committed(events, warehouse):
    good = to_messages(events[:1])[0]
    garbage = InMemoryMessage("ops.shifts", 0, 5, b"LOC-NE-01", b"{not json")
    misrouted = InMemoryMessage("ops.incidents", 0, 0, None, good.value())
    consumer = FakeConsumer([good, garbage, misrouted])

    result = run_batch(consumer, warehouse, LIMITS)

    assert (result.inserted, result.rejected) == (1, 2)
    rows = warehouse._con.execute(
        "select kafka_topic, error from raw.rejected_events order by kafka_topic"
    ).fetchall()
    assert rows[0][0] == "ops.incidents" and "does not belong" in rows[0][1]
    assert rows[1][0] == "ops.shifts"
    assert ("ops.shifts", 0) in consumer.committed


def test_stops_at_max_messages(events, warehouse):
    consumer = FakeConsumer(to_messages(events))
    limits = Limits(max_messages=250, max_seconds=60, idle_seconds=0, poll_size=100)

    result = run_batch(consumer, warehouse, limits)

    assert result.messages == 250
    assert len(consumer.pending) == len(events) - 250


def test_stops_when_idle(warehouse):
    ticks = iter(range(100))
    limits = Limits(max_messages=10, max_seconds=60, idle_seconds=3)

    result = run_batch(FakeConsumer([]), warehouse, limits, clock=lambda: next(ticks))

    assert result.messages == 0
