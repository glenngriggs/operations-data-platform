"""Reference data, read from the dbt seeds so the generator and the warehouse agree."""

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path

SEEDS_DIR = Path(__file__).resolve().parent.parent / "dbt" / "seeds"


@dataclass(frozen=True)
class Location:
    location_id: str
    region_id: str
    state: str
    capacity: int


def load_locations(seeds_dir: Path = SEEDS_DIR) -> list[Location]:
    path = seeds_dir / "locations.csv"
    if not path.exists():
        raise FileNotFoundError(f"Reference data not found: {path}")
    with path.open(newline="") as f:
        return [
            Location(
                location_id=row["location_id"],
                region_id=row["region_id"],
                state=row["state"],
                capacity=int(row["capacity"]),
            )
            for row in csv.DictReader(f)
        ]


def load_role_ids(seeds_dir: Path = SEEDS_DIR) -> list[str]:
    with (seeds_dir / "staff_roles.csv").open(newline="") as f:
        return [row["role_id"] for row in csv.DictReader(f)]


def load_holidays(seeds_dir: Path = SEEDS_DIR) -> set[date]:
    with (seeds_dir / "holidays.csv").open(newline="") as f:
        return {date.fromisoformat(row["holiday_date"]) for row in csv.DictReader(f)}
