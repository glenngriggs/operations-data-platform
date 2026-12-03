"""Where the loader writes: DuckDB on a laptop, Snowflake in the cloud.

Both implementations run the same SQL. Snowflake's TIMESTAMP is TIMESTAMP_NTZ, which
matches DuckDB's TIMESTAMP, and the Snowflake connection uses qmark binding so the
placeholders match too. Only connecting and the row count of an insert differ.
"""

import logging
import os
from collections.abc import Sequence
from dataclasses import astuple, dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from ops_platform.settings import env_str, require_env

log = logging.getLogger(__name__)

EVENT_TABLES = ("resident_events", "shift_events", "incident_events", "staffing_events")

EVENT_COLUMNS = """
    event_id varchar not null,
    event_type varchar not null,
    schema_version integer not null,
    occurred_at timestamp not null,
    location_id varchar not null,
    payload varchar not null,
    kafka_topic varchar not null,
    kafka_partition integer not null,
    kafka_offset bigint not null,
    loaded_at timestamp not null
"""

REJECTED_DDL = """
create table if not exists raw.rejected_events (
    kafka_topic varchar not null,
    kafka_partition integer not null,
    kafka_offset bigint not null,
    message_key varchar,
    payload varchar not null,
    error varchar not null,
    loaded_at timestamp not null
)
"""

# A redelivered message can already be in the table, and one Kafka batch can hold the
# same event twice if the producer retried. Both are skipped here.
INSERT_NEW_EVENTS = """
insert into raw.{table}
select * from staged_events s
where not exists (select 1 from raw.{table} r where r.event_id = s.event_id)
qualify row_number() over (partition by s.event_id order by s.kafka_offset) = 1
"""

INSERT_REJECTED = """
insert into raw.rejected_events
select ?, ?, ?, ?, ?, ?, ?
where not exists (
    select 1 from raw.rejected_events
    where kafka_topic = ? and kafka_partition = ? and kafka_offset = ?
)
"""


@dataclass(frozen=True)
class RawEvent:
    event_id: str
    event_type: str
    schema_version: int
    occurred_at: datetime
    location_id: str
    payload: str
    kafka_topic: str
    kafka_partition: int
    kafka_offset: int


@dataclass(frozen=True)
class RejectedMessage:
    kafka_topic: str
    kafka_partition: int
    kafka_offset: int
    message_key: str | None
    payload: str
    error: str


class Warehouse(Protocol):
    def ensure_tables(self) -> None: ...

    def insert_events(self, table: str, rows: Sequence[RawEvent], loaded_at: datetime) -> int:
        """Insert rows whose event_id is not already stored; return how many were new."""
        ...

    def insert_rejected(self, rows: Sequence[RejectedMessage], loaded_at: datetime) -> None: ...

    def close(self) -> None: ...


def _check_table(table: str) -> None:
    if table not in EVENT_TABLES:
        raise ValueError(f"unknown raw table {table!r}")


def _rejected_params(rows: Sequence[RejectedMessage], loaded_at: datetime) -> list[tuple]:
    return [
        (*astuple(r), loaded_at, r.kafka_topic, r.kafka_partition, r.kafka_offset) for r in rows
    ]


class DuckDBWarehouse:
    def __init__(self, path: str) -> None:
        import duckdb

        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(path)

    def ensure_tables(self) -> None:
        self._con.execute("create schema if not exists raw")
        for table in EVENT_TABLES:
            self._con.execute(f"create table if not exists raw.{table} ({EVENT_COLUMNS})")
        self._con.execute(REJECTED_DDL)

    def insert_events(self, table: str, rows: Sequence[RawEvent], loaded_at: datetime) -> int:
        _check_table(table)
        if not rows:
            return 0
        self._con.execute(
            f"create or replace temp table staged_events as select * from raw.{table} limit 0"
        )
        # DuckDB's executemany runs one statement per row; one multi-row insert is about
        # ten times faster for a poll of a few hundred messages.
        placeholders = ", ".join(["(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"] * len(rows))
        self._con.execute(
            f"insert into staged_events values {placeholders}",
            [value for r in rows for value in (*astuple(r), loaded_at)],
        )
        inserted = self._con.execute(INSERT_NEW_EVENTS.format(table=table)).fetchone()
        return inserted[0] if inserted else 0

    def insert_rejected(self, rows: Sequence[RejectedMessage], loaded_at: datetime) -> None:
        if rows:
            self._con.executemany(INSERT_REJECTED, _rejected_params(rows, loaded_at))

    def close(self) -> None:
        self._con.close()


class SnowflakeWarehouse:
    """Connects as the loader's service user with key-pair authentication.

    RAW is created by snowflake/setup.sql, so the loader role only needs to create and
    insert into tables there.
    """

    def __init__(self) -> None:
        try:
            import snowflake.connector
        except ImportError:
            raise SystemExit(
                "WAREHOUSE=snowflake needs the snowflake extra: pip install -e '.[snowflake]'"
            ) from None

        params = {
            "account": require_env("SNOWFLAKE_ACCOUNT"),
            "user": require_env("SNOWFLAKE_LOADER_USER"),
            "private_key_file": require_env("SNOWFLAKE_LOADER_PRIVATE_KEY_PATH"),
            "role": env_str("SNOWFLAKE_LOADER_ROLE", "OPS_LOADER"),
            "warehouse": env_str("SNOWFLAKE_WAREHOUSE", "OPS_WH"),
            "database": env_str("SNOWFLAKE_DATABASE", "OPS"),
            "schema": "RAW",
            "authenticator": "SNOWFLAKE_JWT",
            "paramstyle": "qmark",
        }
        if passphrase := os.environ.get("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"):
            params["private_key_password"] = passphrase
        self._con = snowflake.connector.connect(**params)

    def ensure_tables(self) -> None:
        cur = self._con.cursor()
        for table in EVENT_TABLES:
            cur.execute(f"create table if not exists raw.{table} ({EVENT_COLUMNS})")
        cur.execute(REJECTED_DDL)

    def insert_events(self, table: str, rows: Sequence[RawEvent], loaded_at: datetime) -> int:
        _check_table(table)
        if not rows:
            return 0
        cur = self._con.cursor()
        cur.execute(
            f"create or replace temporary table staged_events as select * from raw.{table} limit 0"
        )
        cur.executemany(
            "insert into staged_events values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(*astuple(r), loaded_at) for r in rows],
        )
        cur.execute(INSERT_NEW_EVENTS.format(table=table))
        return cur.rowcount or 0

    def insert_rejected(self, rows: Sequence[RejectedMessage], loaded_at: datetime) -> None:
        if rows:
            self._con.cursor().executemany(INSERT_REJECTED, _rejected_params(rows, loaded_at))

    def close(self) -> None:
        self._con.close()


def open_warehouse() -> Warehouse:
    kind = env_str("WAREHOUSE", "duckdb").lower()
    if kind == "duckdb":
        path = env_str("DUCKDB_PATH", "data/ops.duckdb")
        log.info("Writing to DuckDB at %s", path)
        return DuckDBWarehouse(path)
    if kind == "snowflake":
        log.info("Writing to Snowflake")
        return SnowflakeWarehouse()
    raise SystemExit(f"WAREHOUSE must be duckdb or snowflake, got {kind!r}")
