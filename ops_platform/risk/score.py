"""Score upcoming slots and locations, and write the results back to the warehouse."""

import logging
import os
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd

from ops_platform.loader.warehouse import Warehouse
from ops_platform.risk import location
from ops_platform.risk.bundle import ModelBundle
from ops_platform.risk.dataset import KEYS, load_slots
from ops_platform.risk.explain import top_reasons

log = logging.getLogger(__name__)


def table_exists(warehouse: Warehouse, schema: str, table: str) -> bool:
    found = warehouse.read_frame(
        "select count(*) as n from information_schema.tables"
        f" where lower(table_schema) = '{schema}' and lower(table_name) = '{table}'"
    )
    return bool(found["n"].iloc[0])


def score_shifts(warehouse: Warehouse, bundle: ModelBundle, scored_at: datetime) -> int:
    """Append scores for upcoming slots this model version has not scored yet.

    Rows are appended, not replaced: the table keeps what each version said about each
    slot and when, which the drift and performance checks can come back to.
    """
    slots = load_slots(warehouse, closed=False)
    if table_exists(warehouse, "ml", "shift_risk"):
        done = warehouse.read_frame(
            "select location_id, shift_date, shift_type from ml.shift_risk"
            f" where model_version = '{bundle.version}'"
        )
        done["shift_date"] = pd.to_datetime(done["shift_date"]).dt.date
        slots = slots.merge(done, on=KEYS, how="left", indicator=True)
        slots = slots[slots["_merge"] == "left_only"].drop(columns="_merge")
    if slots.empty:
        log.info("No new slots to score")
        return 0

    probability = bundle.predict(slots)
    scores = slots[KEYS + ["prediction_time"]].assign(
        probability=probability,
        is_alert=probability >= bundle.threshold,
        top_reasons=["; ".join(r) for r in top_reasons(bundle, slots)],
        model_version=bundle.version,
        scored_at=scored_at,
    )
    warehouse.write_frame("shift_risk", scores, replace=False)
    log.info("Scored %d slots, %d alerts", len(scores), int(scores["is_alert"].sum()))
    return len(scores)


def score_locations(warehouse: Warehouse, scored_at: datetime) -> int:
    """Rewrite the weekly location risk table; every week is recomputed from the marts."""
    scores = location.score(location.load_weekly(warehouse))
    scores["week_start"] = scores["week_start"].dt.date
    scores = scores.assign(model_version=location.METHOD_VERSION, scored_at=scored_at)
    warehouse.write_frame("location_risk_weekly", scores, replace=True)
    log.info("Scored %d location weeks", len(scores))
    return len(scores)


SERVING_QUERIES = {
    "history": """
        select * from features.feat_location_history
        where as_of_date = (select max(as_of_date) from features.feat_location_history)
    """,
    "locations": "select location_id, region_id, capacity from marts.dim_location",
    "holidays": "select date_day as holiday_date from marts.dim_date where is_holiday",
    "location_risk": """
        select * from ml.location_risk_weekly
        qualify row_number() over (partition by location_id order by week_start desc) = 1
    """,
}


def export_serving(warehouse: Warehouse, path: Path) -> None:
    """Copy what the API needs into a small DuckDB file, replaced in one step.

    The API reads this file instead of the warehouse: DuckDB lets one process write the
    warehouse at a time, and the API should not need warehouse credentials.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    con = duckdb.connect(str(partial))
    try:
        for table, sql in SERVING_QUERIES.items():
            frame = warehouse.read_frame(sql)
            con.register("frame", frame)
            con.execute(f"create table {table} as from frame")
            con.unregister("frame")
    finally:
        con.close()
    os.replace(partial, path)
    log.info("Wrote the serving snapshot to %s", path)
