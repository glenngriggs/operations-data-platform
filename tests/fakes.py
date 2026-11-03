"""A stand-in for confluent_kafka.Consumer that serves messages from memory."""

from collections.abc import Iterable

from ops_platform.events import Event, topic_for


class FakeMessage:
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


class FakeConsumer:
    """Serves messages in order and records commits, like a single-member group.

    restart() serves everything after the committed offsets again, which is what a new
    consumer in the same group would see after a crash.
    """

    def __init__(self, messages: list[FakeMessage]) -> None:
        self.messages = messages
        self.pending = list(messages)
        self.committed: dict[tuple[str, int], int] = {}
        self.commit_calls: list[list[tuple[str, int, int]]] = []

    def consume(self, num_messages: int, timeout: float) -> list[FakeMessage]:
        batch, self.pending = self.pending[:num_messages], self.pending[num_messages:]
        return batch

    def commit(self, *, offsets, asynchronous: bool) -> None:
        assert asynchronous is False
        call = [(tp.topic, tp.partition, tp.offset) for tp in offsets]
        self.commit_calls.append(call)
        for topic, partition, offset in call:
            self.committed[(topic, partition)] = offset

    def restart(self) -> None:
        self.pending = [
            m
            for m in self.messages
            if m.offset() >= self.committed.get((m.topic(), m.partition()), 0)
        ]


def to_messages(events: Iterable[Event], partitions: int = 3) -> list[FakeMessage]:
    """Partition by a stable hash of location_id, as a keyed producer would."""
    next_offset: dict[tuple[str, int], int] = {}
    messages = []
    for event in events:
        topic = topic_for(event)
        partition = sum(event.location_id.encode()) % partitions
        offset = next_offset.get((topic, partition), 0)
        next_offset[(topic, partition)] = offset + 1
        messages.append(
            FakeMessage(
                topic,
                partition,
                offset,
                event.location_id.encode(),
                event.model_dump_json().encode(),
            )
        )
    return messages
