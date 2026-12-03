import os
from dataclasses import dataclass
from pathlib import Path

from ops_platform.settings import env_float, env_int, env_str


@dataclass(frozen=True)
class RiskSettings:
    model_dir: Path
    mlflow_uri: str
    serving_path: Path
    cost_missed: float
    cost_false_alert: float
    retrain_psi: float
    retrain_max_age_days: int

    @classmethod
    def from_env(cls) -> "RiskSettings":
        # MLflow keeps the file store working but asks users to opt in; a local file
        # store needs no database server next to Airflow.
        os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")
        return cls(
            model_dir=Path(env_str("MODEL_DIR", "data/models")),
            mlflow_uri=env_str("MLFLOW_TRACKING_URI", "file:data/mlruns"),
            serving_path=Path(env_str("SERVING_PATH", "data/serving.duckdb")),
            cost_missed=env_float("ALERT_COST_MISSED", 10.0),
            cost_false_alert=env_float("ALERT_COST_FALSE_ALERT", 1.0),
            retrain_psi=env_float("RETRAIN_PSI", 0.25),
            retrain_max_age_days=env_int("RETRAIN_MAX_AGE_DAYS", 90),
        )
