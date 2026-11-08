# Operations Data Platform

A data platform for a fictional residential care provider that runs group homes for adults with intellectual and developmental disabilities across several regions. A Python generator produces operational events (admissions, discharges, transfers, staff shifts, incidents), Kafka carries them to a warehouse, dbt turns them into tested models, and Airflow runs the pipeline every hour. The result is a star schema ready for Power BI.

All data is synthetic and the company is fictional. Residents and staff are IDs, not names, and incidents carry a category and severity but no clinical details.

## Overview

The platform includes:

- A **generator** (Python) that:
  - Simulates 12 homes in 3 regions one hour at a time and only emits events the rules allow: no admission into a full home, no discharge before admission, no overlapping shifts, every shift ends after it starts
  - Takes a seed, so the same seed and start date always produce the same events, event IDs included
  - Publishes a fixed backfill (90 days by default), and in continuous mode keeps publishing in real time afterwards
  - Sends each event to one of three topics by family, keyed by `location_id` so a location's events stay in order

- A **loader** (Python) that:
  - Consumes a bounded batch (a message count, a time limit, or an idle timeout) so Airflow can schedule it
  - Validates every message against the same Pydantic models the generator uses, and sets aside invalid ones in a rejected table
  - Writes to append-only raw tables and skips any `event_id` it already has
  - Commits Kafka offsets only after the warehouse write succeeds (at-least-once delivery)
  - Writes to DuckDB by default, or to Snowflake through environment variables, behind one small interface

- A **dbt project** that:
  - Builds staging, intermediate and marts layers on DuckDB or Snowflake
  - Produces `dim_date`, `dim_location`, `dim_staff_role`, `fct_census_daily`, `fct_shift_coverage` and `fct_incidents`
  - Tests keys, enums and relationships, plus care rules: occupancy never exceeds capacity, no discharge before admission, no overlapping stays, incidents only for residents present
  - Checks source freshness and describes every model and column

- An **Airflow DAG** that:
  - Runs hourly: load a batch, check freshness, then `dbt build` for seeds, staging, intermediate and marts as separate tasks
  - Stops a later layer from building when an earlier layer's tests fail
  - Ends with a short data quality summary in the task log

```
generator ──▶ Kafka ──▶ loader ──▶ raw tables ──▶ staging ──▶ intermediate ──▶ marts ──▶ Power BI
 (seeded)    3 topics   (batch)    DuckDB or      └── dbt, run hourly by Airflow ──┘
             keyed by              Snowflake
             location
```

Delivery is at-least-once and writes are idempotent, so a crash, a replayed batch or a rerun of the whole backfill never duplicates or loses an event in the warehouse. KPI definitions for Power BI are in [docs/metrics.md](docs/metrics.md).

More detail on the design is in [docs/designs/operations-platform.md](docs/designs/operations-platform.md).

## Project Structure

```
.
├── ops_platform/
│   ├── events.py              # Pydantic event models and the event type to topic mapping
│   ├── reference.py           # Reads locations and roles from the dbt seed files
│   ├── settings.py            # Environment variable and logging helpers
│   ├── backfill.py            # Backfill straight into the warehouse, without Kafka
│   ├── generator/
│   │   ├── simulation.py      # The group home simulation and its rules
│   │   ├── publisher.py       # Kafka producer and topic creation
│   │   └── __main__.py        # CLI: backfill or continuous
│   └── loader/
│       ├── warehouse.py       # Warehouse interface with DuckDB and Snowflake versions
│       ├── batch.py           # Bounded consume, write, then commit loop
│       └── __main__.py        # CLI: one batch from Kafka
├── dbt/
│   ├── seeds/                 # Regions, locations, staff roles
│   ├── models/staging/        # Sources, freshness, one view per event family and seed
│   ├── models/intermediate/   # Resident stays and shifts
│   ├── models/marts/          # Dimensions and facts
│   ├── tests/                 # Singular tests and custom generic tests
│   ├── macros/                # JSON field access per adapter, schema names, quality summary
│   └── profiles.yml           # DuckDB and Snowflake targets from environment variables
├── dags/
│   └── operations_pipeline.py # The Airflow DAG
├── snowflake/
│   └── setup.sql              # Warehouse, database, schemas, roles and grants
├── docker/                    # Dockerfiles for the generator and Airflow
├── docker-compose.yml         # Kafka, generator, Airflow
├── scripts/
│   ├── check_secrets.py       # Secret scan for tracked files
│   └── install-git-hooks.sh   # Installs the scan as a pre-commit hook
├── tests/                     # Unit and end-to-end tests
├── docs/
│   ├── designs/               # Design doc
│   └── metrics.md             # KPI definitions and DAX measures
├── .env.example
└── pyproject.toml
```

## Setup

Requires Python 3.12, and Docker for the full pipeline (on Windows, Docker Desktop with WSL integration turned on).

```bash
git clone https://github.com/glenngriggs/operations-data-platform.git
cd operations-data-platform

python3 -m venv .venv
.venv/bin/pip install -e ".[dbt,dev]"
cp .env.example .env
```

Nothing in `.env` is required for DuckDB. For Docker Compose, set `AIRFLOW_UID` to your user ID so the warehouse file in `./data` belongs to you:

```bash
sed -i "s/^AIRFLOW_UID=.*/AIRFLOW_UID=$(id -u)/" .env
```

## Running

```bash
docker compose up -d --build
```

This starts Kafka, the generator and Airflow. The generator publishes 90 days of history and then keeps publishing new events as they happen. The DAG is unpaused and runs every hour, starting with one run right away. Open http://localhost:8080 to watch it, or trigger a run:

```bash
docker compose exec airflow airflow dags trigger operations_pipeline
```

The warehouse is `data/ops.duckdb`. DuckDB allows one writer at a time, so read it while no DAG run is active:

```bash
.venv/bin/python -c "import duckdb; print(duckdb.connect('data/ops.duckdb', read_only=True).sql('select * from marts.fct_census_daily order by date_day desc limit 5'))"
```

Restarting the generator on the same day publishes the same history again with the same event IDs, and the loader skips all of it. To start over, run `docker compose down -v` and delete `data/ops.duckdb`.

### Without Docker

```bash
.venv/bin/python -m ops_platform.backfill --days 90
.venv/bin/dbt build --project-dir dbt --profiles-dir dbt
.venv/bin/dbt run-operation quality_summary --project-dir dbt --profiles-dir dbt
```

The backfill command runs the simulation and passes the events to the loader through an in-memory consumer instead of Kafka. Everything after the broker is the same code. With a Kafka broker of your own on `localhost:9092`, the two halves run separately:

```bash
.venv/bin/python -m ops_platform.generator --backfill-days 90
.venv/bin/python -m ops_platform.loader
```

### With Snowflake

1. Create a key pair for each service user (the loader and dbt):

   ```bash
   openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out loader_key.p8 -nocrypt
   openssl rsa -in loader_key.p8 -pubout -out loader_key.pub
   ```

   Repeat for `transformer_key.p8`. Keep the keys outside the repository.

2. Paste the public keys into `snowflake/setup.sql` and run it as an administrator. It creates the `OPS_WH` warehouse, the `OPS` database, the `RAW`, `STAGING`, `INTERMEDIATE` and `MARTS` schemas, and the `OPS_LOADER`, `OPS_TRANSFORMER` and `OPS_REPORTER` roles.

3. Install the Snowflake extras and set the variables in `.env` (see the Snowflake block in `.env.example`):

   ```bash
   .venv/bin/pip install -e ".[dbt,snowflake]"
   set -a; . ./.env; set +a
   WAREHOUSE=snowflake .venv/bin/python -m ops_platform.backfill --days 90
   WAREHOUSE=snowflake .venv/bin/dbt build --project-dir dbt --profiles-dir dbt
   ```

The loader connects as the loader user and dbt as the transformer user, so each only has the access its role grants. Give `OPS_REPORTER` to the people or service account that read reports.

The Snowflake path shares its SQL with DuckDB and the dbt models use only portable SQL, but it has not been run against a live Snowflake account as part of this project. Tests and CI run on DuckDB.

### Configuration

All settings are environment variables and can go in `.env`. The full list is in [.env.example](.env.example). The most common ones:

| Variable | Default | Meaning |
|---|---|---|
| `WAREHOUSE` | `duckdb` | `duckdb` or `snowflake`, for both the loader and dbt |
| `DUCKDB_PATH` | `data/ops.duckdb` | DuckDB file, relative to where the command runs |
| `KAFKA_BOOTSTRAP_SERVERS` | `localhost:9092` | Kafka broker |
| `GENERATOR_SEED` | `42` | Seed for the simulation |
| `GENERATOR_BACKFILL_DAYS` | `90` | Days of history before today |
| `LOADER_MAX_MESSAGES` | `100000` | Most messages one loader run reads |
| `LOADER_MAX_SECONDS` | `300` | Longest one loader run lasts |
| `LOADER_IDLE_SECONDS` | `10` | Stop after this long with no new messages |
| `AIRFLOW_UID` | `50000` | User the Airflow container runs as |

## Running Tests

```bash
.venv/bin/python -m pytest
.venv/bin/python -m pytest -m "not e2e"
```

- Generator tests replay a 90-day backfill and check capacity, resident movements, incidents and shift overlaps, and that a seed reproduces the same events
- Loader tests use an in-memory consumer instead of a broker. They cover loading the same events twice, duplicates inside one batch, offsets left alone when a write fails, and a crash halfway through a run with nothing lost or doubled
- The end-to-end test (`-m e2e`) runs a 14-day backfill into a fresh DuckDB file, then `dbt build`, source freshness and the quality summary
- The DAG test is skipped unless Airflow is installed

CI runs the secret scan, ruff, the test suite, and a 30-day backfill with `dbt build` on every push.

## Data Quality

- The loader rejects messages that fail validation or arrive on the wrong topic, and keeps them in `raw.rejected_events` with the error
- dbt tests run as part of every layer's build, so a failure in staging stops intermediate and marts from building on bad data
- Source freshness warns after 2 hours without a load and fails after 12
- The quality summary logs row counts and last load time per raw table, rejected messages, and the last 7 days of occupancy, staffing coverage and incident rate

## Security

- No secrets are in the repository. `.env`, key files and the DuckDB file are git-ignored
- `python scripts/check_secrets.py` scans tracked files for keys and passwords, and `sh scripts/install-git-hooks.sh` runs it before each commit
- Snowflake service users sign in with key pairs only, and each role gets the least access it needs: the loader writes `RAW`, dbt reads `RAW` and writes the model schemas, reporting reads `MARTS`
- The Compose setup turns off Airflow login and is meant for a laptop only

## References

- [Apache Kafka](https://kafka.apache.org/documentation/) and [confluent-kafka-python](https://docs.confluent.io/platform/current/clients/confluent-kafka-python/html/index.html)
- [dbt](https://docs.getdbt.com/docs/introduction), [dbt-duckdb](https://github.com/duckdb/dbt-duckdb) and [dbt-snowflake](https://docs.getdbt.com/docs/core/connect-data-platform/snowflake-setup)
- [Apache Airflow](https://airflow.apache.org/docs/apache-airflow/stable/index.html)
- [DuckDB](https://duckdb.org/docs/)
- [Snowflake](https://docs.snowflake.com/) and [key-pair authentication](https://docs.snowflake.com/en/user-guide/key-pair-auth)
