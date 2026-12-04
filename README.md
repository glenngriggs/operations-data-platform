# Operations Data Platform

[![ci](https://github.com/glenngriggs/operations-data-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/glenngriggs/operations-data-platform/actions/workflows/ci.yml)

An event-driven operations data platform for a fictional company that runs capacity-limited sites across several regions. A Python generator produces operational events (admissions, discharges and transfers between sites, staff shifts and staffing, incidents), Kafka carries them to a warehouse, dbt turns them into tested models, and Airflow runs the pipeline every hour. The end result is a star schema for Power BI and a staffing risk ML model that flags shifts likely to be understaffed a week in advance. For the risk model, logistic regression and LightGBM are compared on past weeks, and the better one gives each shift a calibrated probability along with its top reasons (from SHAP).

All data is synthetic and the company is fictional. People are identified by ID instead of name, and incidents only have a category and severity (no free text). The risk model scores shifts and locations, not individual employees.

On every push to main, CI runs a fresh 2-year backfill and publishes the latest [staffing risk report and dbt docs](https://glenngriggs.github.io/operations-data-platform/).

<p align="center">
  <img src="docs/images/dbt-lineage-compact.png" alt="dbt lineage graph from raw tables to model features" width="100%">
</p>
<p align="center">
  <img src="docs/images/precision-recall.png" alt="Precision and recall of the model against the baseline" height="240">
  <img src="docs/images/location-risk.png" alt="Weekly location risk for three locations" height="240">
</p>
<p align="center"><sub>Top: dbt lineage from raw events to model features. Bottom: two charts from the staffing risk report.</sub></p>

## Overview

The platform includes:

- A **generator** (Python) that:
  - Simulates 12 sites in 3 regions one hour at a time and only emits events the rules allow: no admission into a full site, no discharge before admission, no overlapping shifts, every shift ends after it starts
  - Takes a seed, so the same seed and start date always produce the same events, event IDs included
  - Publishes each staffing slot a week ahead, reports how it was staffed once it ends, and reports weekly headcount and turnover per location. Call-out rates are driven by a few known effects, described in [docs/data.md](docs/data.md)
  - Publishes a fixed backfill (2 years in Docker Compose), then keeps publishing in real time when run in continuous mode
  - Sends each event to one of four topics by family, keyed by `location_id` so a location's events stay in order

- A **loader** (Python) that:
  - Consumes a bounded batch (a message count, a time limit, or an idle timeout) so Airflow can schedule it
  - Validates every message against the same Pydantic models the generator uses, and writes invalid ones to a rejected table
  - Writes to append-only raw tables and skips any `event_id` it already has
  - Commits Kafka offsets only after the warehouse write succeeds (at-least-once delivery)
  - Writes to DuckDB by default, or to Snowflake if set through environment variables, using the same interface for both

- A **dbt project** that:
  - Builds staging, intermediate and marts layers on DuckDB or Snowflake
  - Produces `dim_date`, `dim_location`, `dim_staff_role`, `fct_census_daily`, `fct_shift_coverage`, `fct_incidents`, `fct_shift_staffing` and `fct_location_staffing_weekly`
  - Builds model features in a separate `features` schema, using only data that was available when the shift was published
  - Tests keys, enums and relationships, plus business rules: occupancy never exceeds capacity, no discharge before admission, no overlapping stays, incidents only for residents present
  - Checks source freshness and describes every model and column

- A **staffing risk model** (Python) that:
  - Predicts, a week ahead, the probability that a shift ends up with fewer staff than it needs, with an alert flag and the top reasons from SHAP
  - Compares logistic regression and LightGBM against a historical-rate baseline on a time-based split, then calibrates the chosen model and sets the alert threshold based on the cost of a missed shift compared to a false alert
  - Scores each location weekly with rolling z-scores of call-outs, understaffing, agency use, overtime, turnover and open positions
  - Writes scores back to the warehouse with the model version and scoring time, logs every training run to MLflow, and retrains when input drift (PSI) or the model's age passes a threshold
  - Writes an HTML report: calibration, precision and recall, performance by region and location size, top features and location risk trends

- A **FastAPI service** that scores a week of planned shifts for a location and returns the latest location risk

- Two **Airflow DAGs** that:
  - Run hourly: load a batch, check freshness, `dbt build` for seeds, staging, intermediate, marts and features as separate tasks, score staffing risk, test the scores, then log a short data quality summary
  - Stop a later layer from building when an earlier layer's tests fail
  - Run weekly: check drift, and only retrain, rescore and write the report if needed

```
generator ──▶ Kafka ──▶ loader ──▶ raw tables ──▶ staging ──▶ intermediate ──▶ marts ──▶ Power BI
 (seeded)    4 topics   (batch)    DuckDB or      └── dbt, run hourly by Airflow ──┘   │
             keyed by              Snowflake                                           ▼
             location                              ml scores ◀── risk model ◀── features
                                                       │          (MLflow)
                                                       ▼
                                                  FastAPI, report
```

Delivery is at-least-once and writes are idempotent, so if there's a crash, a replayed batch or a full backfill rerun, events in the warehouse don't get duplicated or lost. KPI definitions for Power BI are in [docs/metrics.md](docs/metrics.md).

More detail on the design is in [docs/designs/operations-platform.md](docs/designs/operations-platform.md) and [docs/designs/staffing-risk.md](docs/designs/staffing-risk.md).

## Staffing Risk ML Model

Each staffing slot (a location, date and shift type) is scored when its schedule is published, 7 days before the shift. The inputs are things a scheduler would know at that point: how many staff the slot needs and how many are scheduled, the calendar, and the location's recent history of call-outs, understaffing, agency use, overtime, turnover and open positions. Logistic regression and LightGBM are both trained on the oldest data, and whichever does better on the next few months is calibrated and kept. The newest months are only used at the end, to compare it against a simple baseline: the historical understaffing rate for the same location and shift type.

On a 2-year backfill, LightGBM was chosen and beat the baseline's PR-AUC by about 40% (0.121 against 0.088). At the default threshold it flags about 1 in 10 slots, and those slots end up understaffed about 2.6 times as often as average. The full numbers and the model's limits are in [docs/model-card.md](docs/model-card.md).

## Screenshots

The dbt lineage, from the raw event tables through staging and the marts to the model features:

![dbt lineage graph from raw tables to model features](docs/images/dbt-lineage.png)

Two charts from the staffing risk report, on weeks held out from training. The calibrated probabilities are close to the observed rate, though a bit low at the high end (left). The model also ranks understaffed shifts better than the historical-rate baseline (right):

<p>
  <img src="docs/images/reliability.png" alt="Reliability plot of predicted against observed understaffing" width="49%">
  <img src="docs/images/precision-recall.png" alt="Precision and recall of the model against the baseline" width="49%">
</p>

Weekly location risk for the three locations that scored highest in the latest week. Two of them went above the elevated line in October and stayed there for most of November:

![Weekly location risk for three locations](docs/images/location-risk.png)

## Project Structure

```
.
├── ops_platform/
│   ├── events.py              # Pydantic event models and the event type to topic mapping
│   ├── reference.py           # Reads locations and roles from the dbt seed files
│   ├── settings.py            # Environment variable and logging helpers
│   ├── backfill.py            # Backfill straight into the warehouse, without Kafka
│   ├── generator/
│   │   ├── simulation.py      # The site simulation and its rules
│   │   ├── staffing.py        # Staffing rules: required staff, call-out and turnover rates
│   │   ├── publisher.py       # Kafka producer and topic creation
│   │   └── __main__.py        # CLI: backfill or continuous
│   ├── loader/
│   │   ├── warehouse.py       # Warehouse interface with DuckDB and Snowflake versions
│   │   ├── batch.py           # Bounded consume, write, then commit loop
│   │   └── __main__.py        # CLI: one batch from Kafka
│   ├── risk/
│   │   ├── dataset.py         # Features from the warehouse and the time-based split
│   │   ├── models.py          # Baseline, candidates, calibration, alert threshold
│   │   ├── train.py           # Backtest, choice, refit, MLflow logging
│   │   ├── explain.py         # SHAP values and per-shift reasons
│   │   ├── location.py        # Weekly location risk from rolling z-scores
│   │   ├── drift.py           # PSI and the retrain rule
│   │   ├── score.py           # Write-back to the warehouse and the serving snapshot
│   │   ├── report.py          # HTML report
│   │   └── __main__.py        # CLI: train, score, drift, report
│   └── api/
│       ├── schemas.py         # Request and response models with validation
│       └── app.py             # FastAPI app
├── dbt/
│   ├── seeds/                 # Regions, locations, staff roles
│   ├── models/staging/        # Sources, freshness, one view per event family and seed
│   ├── models/intermediate/   # Resident stays and shifts
│   ├── models/marts/          # Dimensions and facts
│   ├── models/features/       # Model inputs, as of each prediction time
│   ├── models/ml/             # Sources and tests for the score tables
│   ├── tests/                 # Singular tests and custom generic tests
│   ├── macros/                # JSON field access per adapter, schema names, quality summary
│   └── profiles.yml           # DuckDB and Snowflake targets from environment variables
├── dags/
│   ├── operations_pipeline.py # Hourly: load, dbt, score
│   └── staffing_risk_retrain.py # Weekly: drift check and retrain
├── snowflake/
│   └── setup.sql              # Warehouse, database, schemas, roles and grants
├── docker/                    # Dockerfiles for the generator, Airflow and the API
├── docker-compose.yml         # Kafka, generator, Airflow, API, MLflow UI
├── pages/
│   └── index.html             # Landing page for the published report and dbt docs
├── scripts/
│   ├── check_secrets.py       # Secret scan for tracked files
│   └── install-git-hooks.sh   # Installs the scan as a pre-commit hook
├── tests/                     # Unit and end-to-end tests
├── docs/
│   ├── designs/               # Design docs
│   ├── images/                # README screenshots
│   ├── data.md                # Synthetic staffing effects and volumes
│   ├── model-card.md          # Staffing risk model performance and limits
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
.venv/bin/pip install -e ".[dbt,ml,api,dev]"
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

This starts Kafka, the generator, Airflow, the risk API and the MLflow UI. The generator publishes 2 years of history and then keeps publishing new events as they happen. Both DAGs start unpaused, and the hourly one runs right away. The first run loads the history, trains a first model and scores the coming week. Open http://localhost:8080 to watch it, or trigger a run:

```bash
docker compose exec airflow airflow dags trigger operations_pipeline
```

The warehouse is `data/ops.duckdb`. DuckDB allows one writer at a time, so read it while no DAG run is active:

```bash
.venv/bin/python -c "import duckdb; print(duckdb.connect('data/ops.duckdb', read_only=True).sql('select * from marts.fct_census_daily order by date_day desc limit 5'))"
```

Once the first run has finished:

- http://localhost:8000/docs is the API. `POST /shift-risk/week` takes a location, a Monday and up to 21 planned shifts, and returns each shift's probability, alert flag and top reasons. `GET /locations/{location_id}/risk` returns the latest weekly location risk
- http://localhost:5000 is MLflow, with each training run's metrics, reliability plot and model file
- `ml.shift_risk` and `ml.location_risk_weekly` in the warehouse hold the scores

```bash
curl -s -X POST localhost:8000/shift-risk/week -H 'Content-Type: application/json' -d '{
  "location_id": "LOC-SE-02", "week_start": "2026-12-07",
  "shifts": [{"shift_date": "2026-12-07", "shift_type": "overnight", "required_staff": 2, "scheduled_staff": 1}]}'
```

If you restart the generator on the same day, it republishes the same history with the same event IDs, and the loader skips all of it. To start over, run `docker compose down -v` and delete everything in `data/`.

### Without Docker

```bash
.venv/bin/python -m ops_platform.backfill --days 730
.venv/bin/dbt build --project-dir dbt --profiles-dir dbt
.venv/bin/dbt run-operation quality_summary --project-dir dbt --profiles-dir dbt

.venv/bin/python -m ops_platform.risk train     # backtest, choose, calibrate, save a version
.venv/bin/python -m ops_platform.risk score     # score the coming week and locations
.venv/bin/python -m ops_platform.risk drift     # exit code 99 means no retrain is needed
.venv/bin/python -m ops_platform.risk report    # data/reports/staffing-risk.html
.venv/bin/uvicorn ops_platform.api.app:app      # http://localhost:8000/docs
```

The backfill command runs the simulation and passes the events to the loader through an in-memory consumer instead of Kafka. The code after the broker is the same either way. If you have your own Kafka broker on `localhost:9092`, you can run the generator and loader separately:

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

2. Paste the public keys into `snowflake/setup.sql` and run it as an administrator. It creates the `OPS_WH` warehouse, the `OPS` database, the `RAW`, `STAGING`, `INTERMEDIATE`, `MARTS`, `FEATURES` and `ML` schemas, and the `OPS_LOADER`, `OPS_TRANSFORMER` and `OPS_REPORTER` roles.

3. Install the Snowflake extras and set the variables in `.env` (see the Snowflake block in `.env.example`):

   ```bash
   .venv/bin/pip install -e ".[dbt,snowflake]"
   set -a; . ./.env; set +a
   WAREHOUSE=snowflake .venv/bin/python -m ops_platform.backfill --days 90
   WAREHOUSE=snowflake .venv/bin/dbt build --project-dir dbt --profiles-dir dbt
   ```

The loader connects as the loader user, and dbt and the risk model as the transformer user, so each one only has the access its role grants. Grant `OPS_REPORTER` to whoever needs to read reports.

The loader shares its SQL between DuckDB and Snowflake, and the dbt models use portable SQL, so the same project runs on either. Tests and CI run on DuckDB.

### Configuration

All settings are environment variables and can go in `.env`. The full list is in [.env.example](.env.example). The most common ones are:

| Variable | Default | Meaning |
|---|---|---|
| `WAREHOUSE` | `duckdb` | `duckdb` or `snowflake`, for both the loader and dbt |
| `DUCKDB_PATH` | `data/ops.duckdb` | DuckDB file, relative to where the command runs |
| `KAFKA_BOOTSTRAP_SERVERS` | `localhost:9092` | Kafka broker |
| `GENERATOR_SEED` | `42` | Seed for the simulation |
| `GENERATOR_BACKFILL_DAYS` | `730` | Days of history before today |
| `LOADER_MAX_MESSAGES` | `100000` | Most messages one loader run reads |
| `LOADER_MAX_SECONDS` | `300` | Longest one loader run lasts |
| `LOADER_IDLE_SECONDS` | `10` | Stop after this long with no new messages |
| `MODEL_DIR` | `data/models` | Where model versions are saved |
| `MLFLOW_TRACKING_URI` | `file:data/mlruns` | MLflow tracking store |
| `SERVING_PATH` | `data/serving.duckdb` | Snapshot the API reads |
| `ALERT_COST_MISSED` | `10` | Cost of a missed understaffed shift, relative to a false alert |
| `ALERT_COST_FALSE_ALERT` | `1` | Cost of a false alert |
| `RETRAIN_PSI` | `0.25` | Retrain when an input's PSI passes this |
| `RETRAIN_MAX_AGE_DAYS` | `90` | Retrain when the model is older than this |
| `AIRFLOW_UID` | `50000` | User the Airflow, API and MLflow containers run as |

## Running Tests

```bash
.venv/bin/python -m pytest
.venv/bin/python -m pytest -m "not e2e"
```

- Generator tests replay a 90-day backfill and check capacity, resident movements, incidents and shift overlaps, and that a seed reproduces the same events. Staffing tests check that slots are published a week ahead and closed once, that weekly headcounts add up, and, over 2 years, that every documented effect raises understaffing
- Loader tests use an in-memory consumer instead of a broker. They cover loading the same events twice, duplicates inside one batch, offsets not being committed when a write fails, and a crash halfway through a run with nothing lost or doubled
- The leakage test builds the features twice, from all events and from only what was known at a cutoff, and fails if any slot's features differ
- Risk tests cover the time split, the threshold, PSI and the retrain rule, that location risk ignores later weeks, and that scores are written once per slot and model version
- API tests check request validation: one Monday-to-Sunday week, valid shift types, scheduled staff within required, no duplicates
- The end-to-end tests (`-m e2e`) run a 14-day backfill through `dbt build`, freshness and the quality summary, and a 150-day backfill through `dbt build`, training, scoring, dbt tests on the scores, the report and the API, including that the API builds the same features as dbt
- The DAG test is skipped unless Airflow is installed

CI runs the secret scan, ruff and the test suite on every push. It then runs a 2-year backfill through `dbt build`, training, scoring, the score tests and the report. On main, it also publishes the report and the dbt docs to GitHub Pages.

## Data Quality

- The loader rejects messages that fail validation or arrive on the wrong topic, and keeps them in `raw.rejected_events` with the error
- dbt tests run as part of every layer's build, so a failure in staging stops intermediate and marts from building on bad data
- Source freshness warns after 2 hours without a load and fails after 12
- The quality summary logs row counts and last load time per raw table, rejected messages, and the last 7 days of occupancy, staffing coverage and incident rate

## Security

- There are no secrets in the repository. `.env`, key files and the DuckDB file are git-ignored
- `python scripts/check_secrets.py` scans tracked files for keys and passwords, and `sh scripts/install-git-hooks.sh` runs it before each commit
- Snowflake service users sign in with key pairs only, and each role gets the least access it needs: the loader writes `RAW`, dbt reads `RAW` and writes the model schemas, reporting reads `MARTS`
- The API reads only the saved model and a serving snapshot, mounted read-only, and has no warehouse credentials
- None of the models score or rank individual employees (the design doc explains why)
- The Compose setup turns off Airflow login, and the API and MLflow UI have no authentication. It's only meant to run locally

## References

- [Apache Kafka](https://kafka.apache.org/documentation/) and [confluent-kafka-python](https://docs.confluent.io/platform/current/clients/confluent-kafka-python/html/index.html)
- [dbt](https://docs.getdbt.com/docs/introduction), [dbt-duckdb](https://github.com/duckdb/dbt-duckdb) and [dbt-snowflake](https://docs.getdbt.com/docs/core/connect-data-platform/snowflake-setup)
- [Apache Airflow](https://airflow.apache.org/docs/apache-airflow/stable/index.html)
- [DuckDB](https://duckdb.org/docs/)
- [scikit-learn](https://scikit-learn.org/stable/), [LightGBM](https://lightgbm.readthedocs.io/), [SHAP](https://shap.readthedocs.io/) and [MLflow](https://mlflow.org/docs/latest/)
- [FastAPI](https://fastapi.tiangolo.com/)
- [Snowflake](https://docs.snowflake.com/) and [key-pair authentication](https://docs.snowflake.com/en/user-guide/key-pair-auth)
