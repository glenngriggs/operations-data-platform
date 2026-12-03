"""The saved model: estimator, calibrator, threshold and what is needed to check drift."""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from ops_platform.risk.dataset import prepare
from ops_platform.risk.models import PlattCalibrator, predict_raw

log = logging.getLogger(__name__)

LATEST = "LATEST"


@dataclass
class ModelBundle:
    version: str
    trained_at: datetime
    model_name: str
    model: object
    calibrator: PlattCalibrator
    threshold: float
    # The newest days, which the deployed model was calibrated on and not fitted to.
    calibration_start: date
    # Inputs the deployed model was fitted to: the reference for drift checks and the
    # background for SHAP on a linear model.
    reference: pd.DataFrame
    # Test slots from the backtest with their labels and scores, for the report. The
    # deployed model has since been fitted to these days, so it cannot be scored on them.
    backtest: pd.DataFrame
    metrics: dict[str, float] = field(default_factory=dict)

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        return self.calibrator(predict_raw(self.model, prepare(frame)))


def save(bundle: ModelBundle, model_dir: Path) -> Path:
    """Write the bundle under its version and point LATEST at it."""
    model_dir.mkdir(parents=True, exist_ok=True)
    path = model_dir / f"staffing-risk-{bundle.version}.joblib"
    joblib.dump(bundle, path)
    (model_dir / LATEST).write_text(bundle.version + "\n")
    log.info("Saved model %s to %s", bundle.version, path)
    return path


def load_latest(model_dir: Path) -> ModelBundle | None:
    pointer = model_dir / LATEST
    if not pointer.exists():
        return None
    version = pointer.read_text().strip()
    path = model_dir / f"staffing-risk-{version}.joblib"
    if not path.exists():
        raise FileNotFoundError(f"{pointer} names version {version}, but {path} is missing")
    return joblib.load(path)
