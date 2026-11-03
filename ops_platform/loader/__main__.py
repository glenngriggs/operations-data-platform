"""Load one bounded batch of events from Kafka into the raw tables.

python -m ops_platform.loader
"""

import logging

from confluent_kafka import Consumer

from ops_platform.events import TOPICS
from ops_platform.loader.batch import Limits, run_batch
from ops_platform.loader.warehouse import open_warehouse
from ops_platform.settings import configure_logging, env_int, env_str

log = logging.getLogger("ops_platform.loader")


def main() -> None:
    configure_logging()
    limits = Limits(
        max_messages=env_int("LOADER_MAX_MESSAGES", 100_000),
        max_seconds=env_int("LOADER_MAX_SECONDS", 300),
        idle_seconds=env_int("LOADER_IDLE_SECONDS", 10),
    )
    consumer = Consumer(
        {
            "bootstrap.servers": env_str("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092"),
            "group.id": env_str("LOADER_GROUP_ID", "ops-loader"),
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    warehouse = open_warehouse()
    try:
        warehouse.ensure_tables()
        consumer.subscribe(TOPICS)
        result = run_batch(consumer, warehouse, limits)
    finally:
        # With auto commit off, closing does not commit anything the batch did not.
        consumer.close()
        warehouse.close()
    log.info(
        "Loaded %d messages: %d new events, %d rejected",
        result.messages,
        result.inserted,
        result.rejected,
    )


if __name__ == "__main__":
    main()
