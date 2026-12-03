"""Publish synthetic events to Kafka.

python -m ops_platform.generator --backfill-days 90
python -m ops_platform.generator --backfill-days 90 --continuous
"""

import argparse
import logging
import time
from datetime import UTC, date, datetime, timedelta

from ops_platform.generator.publisher import create_producer, ensure_topics, publish
from ops_platform.generator.simulation import Simulation
from ops_platform.reference import load_holidays, load_locations
from ops_platform.settings import configure_logging, env_int, env_str

log = logging.getLogger("ops_platform.generator")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=env_int("GENERATOR_SEED", 42))
    parser.add_argument(
        "--backfill-days",
        type=int,
        default=env_int("GENERATOR_BACKFILL_DAYS", 90),
        help="days of history to publish before today (UTC)",
    )
    parser.add_argument(
        "--start",
        type=date.fromisoformat,
        help="first simulated day, YYYY-MM-DD; overrides --backfill-days",
    )
    parser.add_argument(
        "--continuous",
        action="store_true",
        help="after the history, keep publishing events in real time",
    )
    parser.add_argument("--tick-seconds", type=float, default=env_int("GENERATOR_TICK_SECONDS", 5))
    parser.add_argument(
        "--bootstrap-servers",
        default=env_str("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092"),
    )
    parser.add_argument("--partitions", type=int, default=env_int("KAFKA_TOPIC_PARTITIONS", 3))
    return parser.parse_args()


def main() -> None:
    configure_logging()
    args = parse_args()

    now = datetime.now(UTC)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if args.start:
        start = datetime.combine(args.start, datetime.min.time(), tzinfo=UTC)
    else:
        start = today - timedelta(days=args.backfill_days)
    # A plain backfill stops at midnight so it covers whole days; continuous mode
    # catches up to the current time and carries on from there.
    history_end = now if args.continuous else max(today, start)

    ensure_topics(args.bootstrap_servers, args.partitions)
    producer = create_producer(args.bootstrap_servers)
    sim = Simulation(load_locations(), seed=args.seed, start=start, holidays=load_holidays())

    sent = publish(producer, sim.advance(history_end))
    log.info("Published %d events from %s to %s", sent, start.date(), history_end.isoformat())

    while args.continuous:
        time.sleep(args.tick_seconds)
        sent = publish(producer, sim.advance(datetime.now(UTC)))
        if sent:
            log.info("Published %d events", sent)


if __name__ == "__main__":
    main()
