# Operations Data Platform: Design

## Goal

Give a fictional residential care provider a small, tested pipeline from operational
events to a star schema that Power BI can read. The provider runs group homes for adults
with intellectual and developmental disabilities in several regions. Every record is
synthetic: residents and staff are IDs, and there are no free-text clinical notes.

The platform should run on one laptop for free (Kafka in Docker, DuckDB as the
warehouse) and move to Snowflake by changing environment variables, not code.

## Data flow

```
generator ──▶ Kafka (3 topics, keyed by location_id) ──▶ loader ──▶ raw tables
                                                                       │
                          Power BI ◀── marts ◀── intermediate ◀── staging (dbt)
```

Airflow runs the loader as a bounded batch, then `dbt build` one layer at a time, then a
short data quality summary.

## Folder structure

```
.
├── ops_platform/
│   ├── events.py            # Pydantic event models shared by generator and loader
│   ├── reference.py         # Reads locations and roles from the dbt seeds
│   ├── topics.py            # Event type to topic mapping
│   ├── generator/           # Simulation rules, Kafka publisher, CLI
│   ├── loader/              # Warehouse interface, DuckDB and Snowflake, batch loop, CLI
│   └── quality.py           # Data quality summary run at the end of the DAG
├── dbt/                     # dbt project: seeds, staging, intermediate, marts, tests
├── airflow/dags/            # The pipeline DAG
├── snowflake/setup.sql      # Warehouse, database, schemas, roles, grants
├── docker/                  # Dockerfiles for the generator and Airflow
├── docker-compose.yml       # Kafka (KRaft), generator, Airflow
├── scripts/                 # Secret scan and hook installer
├── tests/                   # Unit and end-to-end tests
└── docs/                    # This document and the KPI definitions
```

## Reference data

Reference data lives in dbt seeds, because it changes rarely and both sides need it: dbt
loads it into the warehouse, and the generator reads the same CSV files to know each
location's capacity. One copy means the generator can never invent a location the
warehouse does not know.

| Seed | Columns |
|---|---|
| `regions` | region_id, region_name |
| `locations` | location_id, location_name, region_id, state, capacity, opened_on |
| `staff_roles` | role_id, role_name, is_direct_care |

Roles are `DSP` (direct support professional), `HM` (house manager) and `RN` (nurse).

## Event schemas

Every event is a JSON object with this envelope:

| Field | Type | Notes |
|---|---|---|
| event_id | UUID | Unique per event. The loader deduplicates on it |
| event_type | string | One of the six types below |
| schema_version | integer | `1`. A breaking change adds a new version and a new model |
| occurred_at | ISO 8601 timestamp, UTC | When it happened, not when it was sent |
| location_id | string | The location the event belongs to. Also the Kafka key |

Type-specific fields:

| event_type | Topic | Fields |
|---|---|---|
| resident_admitted | ops.residents | resident_id |
| resident_discharged | ops.residents | resident_id, discharge_reason |
| resident_transferred | ops.residents | resident_id, to_location_id |
| shift_started | ops.shifts | shift_id, staff_id, role_id, scheduled_start, scheduled_end |
| shift_ended | ops.shifts | shift_id, staff_id, role_id |
| incident_reported | ops.incidents | incident_id, resident_id, category, severity |

- `discharge_reason`: family_home, other_provider, independent_living, other
- `category`: fall, medication_error, behavioral, injury, elopement, property_damage, other
- `severity`: low, medium, high, critical

For a transfer, `location_id` is the location the resident leaves, so the transfer is
ordered with the rest of that location's events. The destination is `to_location_id`.

Scheduled times sit on `shift_started` only. The actual start is that event's
`occurred_at`, and the actual end is `shift_ended.occurred_at`.

## Generator rules

The generator is a simulation, not a random event spewer. It keeps the state of every
location and enforces these rules:

- A resident is admitted only when the location has a free bed
- A resident lives at one location at a time
- Discharges, transfers and incidents only happen to a resident currently at that location
- A transfer only happens when another location in the same region has a free bed
- Every shift ends after it starts, and a staff member never works overlapping shifts,
  with at least 8 hours between shifts
- DSP shifts per location follow the census at the start of the day (about one DSP per
  three residents on day and evening shifts, fewer overnight). House managers work
  weekdays. One nurse per region visits one home per weekday

It advances one simulated hour at a time and keeps future events (like the end of a shift
that started earlier) in a priority queue. All randomness comes from one
`random.Random(seed)`, including event IDs, so the same seed and start time produce the
same events byte for byte. Backfill and continuous mode use the same hourly loop, so the
first 90 days of a continuous run match a 90-day backfill.

Continuous mode simulates history from `--start` up to now, then keeps advancing in real
time and publishes each event once the wall clock passes its `occurred_at`. State is in
memory only. A restart with the same seed and start replays the same events, which the
loader then skips as duplicates.

## Kafka

- Three topics, one per event family: `ops.residents`, `ops.shifts`, `ops.incidents`.
  Families have different volumes and consumers may want only one of them. One topic
  per event type would be six topics for little gain.
- Messages are keyed by `location_id`, so all events for a location land in one
  partition and stay in order.
- Cross-location order (a transfer keyed by the origin, a later discharge keyed by the
  destination) is not guaranteed by Kafka. dbt orders events by `occurred_at`, so the
  warehouse does not depend on arrival order.
- The producer uses `acks=all` and idempotence, so a retried send is not duplicated
  within a producer session.

## Loader

- Runs as a bounded batch: it stops after `LOADER_MAX_MESSAGES` messages or when no
  message arrives for `LOADER_IDLE_TIMEOUT_SECONDS`. Airflow can schedule it and see it
  finish, which a long-running consumer would not allow.
- Auto commit is off. For each polled batch it writes to the warehouse first and commits
  the Kafka offsets only after the write succeeds (at-least-once). A crash between write
  and commit re-delivers the batch.
- Writes are idempotent on `event_id`: rows go to a temporary table and are inserted only
  when the `event_id` is not already in the raw table. Re-delivered batches and repeated
  backfills add nothing.
- Each message is validated against the same Pydantic models the generator uses. A
  message that fails validation goes to `raw.rejected_events` with the error and its
  Kafka coordinates, so one bad message cannot block a partition.
- The raw tables store the envelope as typed columns plus the original message as
  `payload` text, and Kafka topic, partition, offset and `loaded_at`. Raw is append only
  and keeps exactly what was received, so staging can be rebuilt at any time.

| Table | Contents |
|---|---|
| raw.resident_events | ops.residents messages |
| raw.shift_events | ops.shifts messages |
| raw.incident_events | ops.incidents messages |
| raw.rejected_events | Messages that failed validation |

### Warehouse interface

The loader talks to a small `Warehouse` protocol (`ensure_tables`, `insert_events`,
`insert_rejected`, `close`) with two implementations, DuckDB and Snowflake. They share
the same insert SQL. The Snowflake connector is switched to `qmark` binding so the SQL
text is identical, and only connection setup and DDL types differ. `WAREHOUSE=duckdb` or
`WAREHOUSE=snowflake` picks one.

## dbt

dbt-duckdb and dbt-snowflake profiles live in `dbt/profiles.yml` and read everything from
environment variables. JSON fields are read through one macro, `json_field`, that has a
DuckDB and a Snowflake version. It is the only adapter-specific SQL in the project.

### Layers

| Layer | Materialization | Models |
|---|---|---|
| staging | view | stg_resident_events, stg_shift_events, stg_incident_events, stg_regions, stg_locations, stg_staff_roles |
| intermediate | view | int_resident_stays, int_shifts |
| marts | table | dim_date, dim_location, dim_staff_role, fct_census_daily, fct_shift_coverage, fct_incidents |

- Staging parses the payload into typed columns and drops duplicate `event_id`s. The
  loader already prevents duplicates. Staging repeats the check because Snowflake does
  not enforce keys and two loaders could race.
- `int_resident_stays` turns admissions, transfers and discharges into one row per stay
  at a location, with a start and an optional end. Census then becomes a join between
  stays and a date spine.
- `int_shifts` joins each `shift_started` to its `shift_ended`.
- Marts are tables because Power BI reads them often and they are small.

### Grain

| Model | Grain |
|---|---|
| fct_census_daily | location, day |
| fct_shift_coverage | location, day, role |
| fct_incidents | incident |
| dim_date | day |
| dim_location | location |
| dim_staff_role | role |

`fct_shift_coverage` is split by role so that it relates to `dim_staff_role`, and it
still sums to location and day.

### Definitions that need a decision

- Census is a midnight census: the residents present at the end of the day (00:00 UTC
  the next morning). This is the usual way to count resident days, and it means a
  resident admitted and transferred on the same day counts once, at the new location.
- A shift belongs to the day of its scheduled start. An overnight shift is not split
  across two days.
- Coverage counts completed shifts only. A shift that has started but not ended has no
  worked hours yet and would make coverage look worse than it is.
- All timestamps are UTC, and days are UTC days. Locations are in a few US time zones; a
  production version would convert to each location's local day.

### Tests

- Generic: `unique`, `not_null`, `relationships`, `accepted_values` on every key and
  enum, and a combined-key uniqueness test on each fact grain.
- Custom generic test `not_greater_than` (census never exceeds capacity, worked hours
  within a shift's actual span).
- Singular tests: no discharge or transfer before admission, no overlapping stays for a
  resident, shifts end after they start, incidents only for residents present.
- Source freshness on `loaded_at`, which measures whether the loader is running. Event
  lateness is a separate question and would be a separate check.
- Every model and column has a description.

## Airflow

One DAG, hourly, no catchup:

```
load_batch ─▶ source_freshness ─▶ dbt_seed ─▶ build_staging ─▶ build_intermediate ─▶ build_marts ─▶ quality_summary
```

Each task is a `BashOperator` calling the same CLI commands a developer runs by hand.
This keeps the DAG small and makes every step reproducible outside Airflow. Splitting
`dbt build` by layer shows in the Airflow UI which layer failed, and a failing staging
test stops the marts from being rebuilt on bad data. `max_active_runs=1` because DuckDB
allows one writer at a time.

## Snowflake

`snowflake/setup.sql` creates a warehouse, the `OPS` database, `RAW`, `ANALYTICS`
schemas and three roles:

| Role | Can |
|---|---|
| OPS_LOADER | Create and insert into tables in RAW |
| OPS_TRANSFORMER | Read RAW, create in ANALYTICS |
| OPS_REPORTER | Read ANALYTICS |

Service users authenticate with key pairs, not passwords.

## Docker Compose

Three services: Kafka (the official `apache/kafka` image in KRaft mode, one node), the
generator, and Airflow in `standalone` mode with SQLite. Standalone is not for
production, but it runs the scheduler, API server and DAG processor in one container,
which is enough for one DAG on a laptop. DuckDB is a file on a volume that only the
Airflow container writes to.

## Things left out on purpose

- Schema registry and Avro. JSON with a `schema_version` field and Pydantic validation is
  enough for six event types owned by one team.
- Exactly-once delivery. At-least-once plus idempotent writes gives the same result in
  the warehouse with far less machinery.
- Incremental dbt models. The data is small enough to rebuild in seconds. Staging would be
  the first place to make incremental on `loaded_at` if volume grew.
- Local time zones per location (see above).
