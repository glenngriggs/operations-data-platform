import logging
from collections.abc import Iterable

from confluent_kafka import KafkaError, KafkaException, Producer
from confluent_kafka.admin import AdminClient, NewTopic

from ops_platform.events import TOPICS, Event, topic_for

log = logging.getLogger(__name__)


def create_producer(bootstrap_servers: str) -> Producer:
    # Idempotence makes librdkafka's internal retries safe, so a retried send is not
    # written twice within one producer session.
    return Producer(
        {
            "bootstrap.servers": bootstrap_servers,
            "enable.idempotence": True,
            "acks": "all",
            "linger.ms": 50,
        }
    )


def ensure_topics(bootstrap_servers: str, partitions: int, replication_factor: int = 1) -> None:
    admin = AdminClient({"bootstrap.servers": bootstrap_servers})
    futures = admin.create_topics(
        [
            NewTopic(t, num_partitions=partitions, replication_factor=replication_factor)
            for t in TOPICS
        ]
    )
    for topic, future in futures.items():
        try:
            future.result()
            log.info("Created topic %s with %d partitions", topic, partitions)
        except KafkaException as exc:
            if exc.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise


def publish(producer: Producer, events: Iterable[Event], flush_timeout: float = 30.0) -> int:
    """Send events keyed by location_id and wait until the broker has acknowledged them all."""
    failures: list[str] = []

    def on_delivery(err: KafkaError | None, msg) -> None:
        if err is not None:
            failures.append(f"{msg.topic()}: {err}")

    count = 0
    for event in events:
        kwargs = {
            "topic": topic_for(event),
            "key": event.location_id.encode(),
            "value": event.model_dump_json().encode(),
            "on_delivery": on_delivery,
        }
        try:
            producer.produce(**kwargs)
        except BufferError:
            # The local queue is full; let it drain and try once more.
            producer.poll(1.0)
            producer.produce(**kwargs)
        producer.poll(0)
        count += 1

    unsent = producer.flush(flush_timeout)
    if unsent:
        raise RuntimeError(f"{unsent} events were not delivered within {flush_timeout}s")
    if failures:
        raise RuntimeError(f"{len(failures)} events failed to deliver, first: {failures[0]}")
    return count
