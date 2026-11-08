from ops_platform.backfill import InMemoryConsumer


class FakeConsumer(InMemoryConsumer):
    """Records each commit call, and can restart from the committed offsets.

    restart() serves everything after the committed offsets again, which is what a new
    consumer in the same group would see after a crash.
    """

    def __init__(self, messages) -> None:
        super().__init__(messages)
        self.commit_calls: list[list[tuple[str, int, int]]] = []

    def commit(self, *, offsets, asynchronous: bool) -> None:
        assert asynchronous is False
        self.commit_calls.append([(tp.topic, tp.partition, tp.offset) for tp in offsets])
        super().commit(offsets=offsets, asynchronous=asynchronous)

    def restart(self) -> None:
        self.pending = [
            m
            for m in self.messages
            if m.offset() >= self.committed.get((m.topic(), m.partition()), 0)
        ]
