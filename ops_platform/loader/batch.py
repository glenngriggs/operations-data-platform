"""One bounded loader run: consume, write to the warehouse, then commit offsets."""

import logging
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from confluent_kafka import KafkaException, Message, TopicPartition
from pydantic import ValidationError

from ops_platform.events import TOPIC_BY_EVENT_TYPE, parse_event
from ops_platform.loader.warehouse import RawEvent, RejectedMessage, Warehouse

log = logging.getLogger(__name__)

TABLE_BY_TOPIC = {
    "ops.residents": "resident_events",
    "ops.shifts": "shift_events",
    "ops.incidents": "incident_events",
    "ops.staffing": "staffing_events",
}


class Consumer(Protocol):
    def consume(self, num_messages: int, timeout: float) -> list[Message]: ...

    def commit(self, *, offsets: list[TopicPartition], asynchronous: bool) -> object: ...


@dataclass(frozen=True)
class Limits:
    max_messages: int
    max_seconds: float
    idle_seconds: float
    poll_size: int = 500


@dataclass
class BatchResult:
    messages: int = 0
    inserted: int = 0
    rejected: int = 0


def run_batch(
    consumer: Consumer,
    warehouse: Warehouse,
    limits: Limits,
    clock: Callable[[], float] = time.monotonic,
) -> BatchResult:
    """Load until max_messages, max_seconds, or idle_seconds without a message.

    Offsets are committed only after the warehouse write returns, so a failed write
    leaves them where they were and the next run reads the same messages again.
    """
    result = BatchResult()
    started = last_message = clock()

    while result.messages < limits.max_messages and clock() - started < limits.max_seconds:
        wanted = min(limits.poll_size, limits.max_messages - result.messages)
        messages = [m for m in consumer.consume(num_messages=wanted, timeout=1.0) if _usable(m)]
        if not messages:
            if clock() - last_message >= limits.idle_seconds:
                break
            continue
        last_message = clock()

        inserted, rejected = _write(warehouse, messages)
        consumer.commit(offsets=_next_offsets(messages), asynchronous=False)

        result.messages += len(messages)
        result.inserted += inserted
        result.rejected += rejected
        log.info(
            "Wrote %d messages (%d new, %d rejected) and committed offsets",
            len(messages),
            inserted,
            rejected,
        )
    return result


def _usable(message: Message) -> bool:
    err = message.error()
    if err is None:
        return True
    if err.fatal():
        raise KafkaException(err)
    log.warning("Skipping consumer error: %s", err)
    return False


def _write(warehouse: Warehouse, messages: Sequence[Message]) -> tuple[int, int]:
    by_table: dict[str, list[RawEvent]] = defaultdict(list)
    rejected: list[RejectedMessage] = []
    for message in messages:
        try:
            table, row = _to_raw_event(message)
        except ValueError as exc:
            rejected.append(_rejection(message, exc))
            continue
        by_table[table].append(row)

    loaded_at = datetime.now(UTC).replace(tzinfo=None)
    inserted = sum(warehouse.insert_events(t, rows, loaded_at) for t, rows in by_table.items())
    warehouse.insert_rejected(rejected, loaded_at)
    for r in rejected:
        log.warning(
            "Rejected %s[%d]@%d: %s", r.kafka_topic, r.kafka_partition, r.kafka_offset, r.error
        )
    return inserted, len(rejected)


def _to_raw_event(message: Message) -> tuple[str, RawEvent]:
    topic = message.topic()
    if topic not in TABLE_BY_TOPIC:
        raise ValueError(f"no raw table for topic {topic}")
    value = message.value() or b""
    try:
        event = parse_event(value)
    except ValidationError as exc:
        # Pydantic's message can be long; the first error is enough to find the problem.
        first = exc.errors()[0]
        raise ValueError(f"{'.'.join(map(str, first['loc']))}: {first['msg']}") from None
    if TOPIC_BY_EVENT_TYPE[event.event_type] != topic:
        raise ValueError(f"{event.event_type} does not belong on {topic}")

    row = RawEvent(
        event_id=str(event.event_id),
        event_type=event.event_type,
        schema_version=event.schema_version,
        occurred_at=event.occurred_at.astimezone(UTC).replace(tzinfo=None),
        location_id=event.location_id,
        payload=value.decode(),
        kafka_topic=topic,
        kafka_partition=message.partition(),
        kafka_offset=message.offset(),
    )
    return TABLE_BY_TOPIC[topic], row


def _rejection(message: Message, exc: Exception) -> RejectedMessage:
    key = message.key()
    return RejectedMessage(
        kafka_topic=message.topic(),
        kafka_partition=message.partition(),
        kafka_offset=message.offset(),
        message_key=key.decode(errors="replace") if key else None,
        payload=(message.value() or b"").decode(errors="replace"),
        error=str(exc),
    )


def _next_offsets(messages: Sequence[Message]) -> list[TopicPartition]:
    # Kafka's committed offset is the next one to read, hence the + 1.
    highest: dict[tuple[str, int], int] = {}
    for m in messages:
        key = (m.topic(), m.partition())
        highest[key] = max(highest.get(key, -1), m.offset())
    return [TopicPartition(t, p, offset + 1) for (t, p), offset in sorted(highest.items())]
