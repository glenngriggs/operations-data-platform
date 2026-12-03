"""Backfill straight into the warehouse without Kafka, for a laptop without Docker and CI.

Events are serialized to JSON and loaded by the same loader code as the Kafka path, so
validation and idempotent writes behave the same way. Only the broker is skipped.

    python -m ops_platform.backfill --days 30
"""

import argparse
import logging
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

from confluent_kafka import TopicPartition

from ops_platform.events import Event, topic_for
from ops_platform.generator.simulation import Simulation
from ops_platform.loader.batch import Limits, run_batch
from ops_platform.loader.warehouse import open_warehouse
from ops_platform.reference import load_holidays, load_locations
from ops_platform.settings import configure_logging, env_int

log = logging.getLogger("ops_platform.backfill")


class InMemoryMessage:
    """The parts of confluent_kafka.Message the loader reads."""

    def __init__(self, topic: str, partition: int, offset: int, key: bytes | None, value: bytes):
        self._topic, self._partition, self._offset = topic, partition, offset
        self._key, self._value = key, value

    def topic(self) -> str:
        return self._topic

    def partition(self) -> int:
        return self._partition

    def offset(self) -> int:
        return self._offset

    def key(self) -> bytes | None:
        return self._key

    def value(self) -> bytes:
        return self._value

    def error(self) -> None:
        return None


class InMemoryConsumer:
    """Serves a list of messages in order and remembers committed offsets."""

    def __init__(self, messages: list[InMemoryMessage]) -> None:
        self.messages = messages
        self.pending = list(messages)
        self.committed: dict[tuple[str, int], int] = {}

    def consume(self, num_messages: int, timeout: float) -> list[InMemoryMessage]:
        batch, self.pending = self.pending[:num_messages], self.pending[num_messages:]
        return batch

    def commit(self, *, offsets: list[TopicPartition], asynchronous: bool) -> None:
        for tp in offsets:
            self.committed[(tp.topic, tp.partition)] = tp.offset


def to_messages(events: Iterable[Event], partitions: int = 3) -> list[InMemoryMessage]:
    """Assign partitions by location_id, as a keyed producer would, and number offsets."""
    next_offset: dict[tuple[str, int], int] = {}
    messages = []
    for event in events:
        topic = topic_for(event)
        partition = sum(event.location_id.encode()) % partitions
        offset = next_offset.get((topic, partition), 0)
        next_offset[(topic, partition)] = offset + 1
        messages.append(
            InMemoryMessage(
                topic,
                partition,
                offset,
                event.location_id.encode(),
                event.model_dump_json().encode(),
            )
        )
    return messages


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=env_int("GENERATOR_SEED", 42))
    parser.add_argument("--days", type=int, default=env_int("GENERATOR_BACKFILL_DAYS", 90))
    parser.add_argument("--start", type=date.fromisoformat, help="first day, YYYY-MM-DD")
    args = parser.parse_args()

    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    if args.start:
        start = datetime.combine(args.start, datetime.min.time(), tzinfo=UTC)
    else:
        start = today - timedelta(days=args.days)
    end = start + timedelta(days=args.days)

    sim = Simulation(load_locations(), seed=args.seed, start=start, holidays=load_holidays())
    events = sim.advance(end)
    warehouse = open_warehouse()
    try:
        warehouse.ensure_tables()
        limits = Limits(max_messages=len(events), max_seconds=3600, idle_seconds=0)
        result = run_batch(InMemoryConsumer(to_messages(events)), warehouse, limits)
    finally:
        warehouse.close()
    log.info(
        "Backfilled %s to %s: %d events, %d new",
        start.date(),
        end.date(),
        len(events),
        result.inserted,
    )


if __name__ == "__main__":
    main()
