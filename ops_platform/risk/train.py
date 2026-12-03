"""Train the shift understaffing model, pick and calibrate it, and save a new version.

A backtest on a time split chooses between the candidates and measures them: the
oldest days train, the next validate and calibrate, the newest test. The chosen recipe
is then fitted again on everything but the newest days, which calibrate it, so the
deployed model has seen recent staffing and its metrics come from the backtest.
"""

import logging
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import mlflow
import pandas as pd

from ops_platform.loader.warehouse import Warehouse
from ops_platform.risk import plots
from ops_platform.risk.bundle import ModelBundle, save
from ops_platform.risk.config import RiskSettings
from ops_platform.risk.dataset import (
    KEYS,
    LABEL,
    drop_warm_up,
    load_slots,
    prepare,
    split_by_date,
    time_split,
)
from ops_platform.risk.models import (
    CANDIDATES,
    Baseline,
    PlattCalibrator,
    alert_metrics,
    alert_threshold,
    evaluate,
    predict_raw,
)

log = logging.getLogger(__name__)

EXPERIMENT = "staffing-risk"
CALIBRATION_SHARE = 0.15


def size_band(capacity: pd.Series) -> pd.Series:
    bands = pd.cut(capacity, bins=[0, 4, 5, 99], labels=["small (4)", "medium (5)", "large (6+)"])
    return bands.astype(str)


def performance_by_group(backtest: pd.DataFrame, threshold: float) -> pd.DataFrame:
    """PR-AUC, Brier and alert precision and recall per region and per location size."""
    scored = backtest.assign(size=size_band(backtest["capacity"]))
    rows = []
    for column in ("region_id", "size"):
        for group, part in scored.groupby(column):
            y, p = part[LABEL].to_numpy(dtype=int), part["probability"].to_numpy()
            row = {"group_by": column.removesuffix("_id"), "group": group, "slots": len(part)}
            row |= evaluate(y, p) | alert_metrics(y, p, threshold)
            rows.append(row)
    return pd.DataFrame(rows)


def backtest(frame: pd.DataFrame, threshold: float) -> tuple[str, dict[str, float], pd.DataFrame]:
    """Choose a candidate on validation and measure it on test, against the baseline."""
    split = time_split(frame)
    y_train = split.train[LABEL].astype(int)
    y_val = split.validation[LABEL].to_numpy(dtype=int)
    y_test = split.test[LABEL].to_numpy(dtype=int)
    log.info(
        "Backtest: %d training slots, %d validation from %s, %d test from %s",
        len(split.train),
        len(split.validation),
        split.validation_start,
        len(split.test),
        split.test_start,
    )

    baseline = Baseline(split.train, LABEL).predict(split.test)
    metrics = {f"baseline_test_{k}": v for k, v in evaluate(y_test, baseline).items()}
    fitted = {}
    for name, fit in CANDIDATES.items():
        model = fitted[name] = fit(prepare(split.train), y_train)
        parts = {"validation": (y_val, split.validation), "test": (y_test, split.test)}
        for part, (y, rows) in parts.items():
            for k, v in evaluate(y, predict_raw(model, prepare(rows))).items():
                metrics[f"{name}_{part}_{k}"] = v

    # The test set plays no part in the choice; it is only measured.
    chosen = max(fitted, key=lambda name: metrics[f"{name}_validation_pr_auc"])
    model = fitted[chosen]
    calibrator = PlattCalibrator(predict_raw(model, prepare(split.validation)), y_val)
    p_test = calibrator(predict_raw(model, prepare(split.test)))
    metrics |= {f"chosen_test_{k}": v for k, v in evaluate(y_test, p_test).items()}
    metrics |= {f"chosen_test_{k}": v for k, v in alert_metrics(y_test, p_test, threshold).items()}

    results = split.test[KEYS + ["region_id", "capacity", LABEL]].assign(
        probability=p_test, baseline=baseline
    )
    return chosen, metrics, results


def train(warehouse: Warehouse, settings: RiskSettings) -> ModelBundle:
    frame = drop_warm_up(load_slots(warehouse, closed=True))
    threshold = alert_threshold(settings.cost_missed, settings.cost_false_alert)
    chosen, metrics, results = backtest(frame, threshold)

    fit_rows, calibration_rows, calibration_start = split_by_date(frame, CALIBRATION_SHARE)
    model = CANDIDATES[chosen](prepare(fit_rows), fit_rows[LABEL].astype(int))
    calibrator = PlattCalibrator(
        predict_raw(model, prepare(calibration_rows)), calibration_rows[LABEL].to_numpy(dtype=int)
    )

    trained_at = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    bundle = ModelBundle(
        version=trained_at.strftime("%Y%m%d%H%M%S"),
        trained_at=trained_at,
        model_name=chosen,
        model=model,
        calibrator=calibrator,
        threshold=threshold,
        calibration_start=calibration_start,
        reference=prepare(fit_rows),
        backtest=results,
        metrics=metrics,
    )
    log.info(
        "Chose %s: test PR-AUC %.3f (baseline %.3f), Brier %.4f (baseline %.4f), threshold %.3f",
        chosen,
        metrics["chosen_test_pr_auc"],
        metrics["baseline_test_pr_auc"],
        metrics["chosen_test_brier"],
        metrics["baseline_test_brier"],
        threshold,
    )
    path = save(bundle, settings.model_dir)
    _log_run(bundle, settings, path)
    return bundle


def _log_run(bundle: ModelBundle, settings: RiskSettings, path: Path) -> None:
    results = bundle.backtest
    mlflow.set_tracking_uri(settings.mlflow_uri)
    mlflow.set_experiment(EXPERIMENT)
    with mlflow.start_run(run_name=bundle.version), tempfile.TemporaryDirectory() as tmp:
        mlflow.set_tags({"model_version": bundle.version, "model_name": bundle.model_name})
        mlflow.log_params(
            {
                "calibration_start": bundle.calibration_start,
                "threshold": round(bundle.threshold, 4),
                "cost_missed": settings.cost_missed,
                "cost_false_alert": settings.cost_false_alert,
            }
        )
        mlflow.log_metrics(bundle.metrics)
        reliability = Path(tmp) / "reliability.png"
        y, p = results[LABEL].to_numpy(dtype=int), results["probability"].to_numpy()
        plots.reliability(y, p).savefig(reliability, dpi=120)
        groups = Path(tmp) / "performance_by_group.csv"
        performance_by_group(results, bundle.threshold).to_csv(groups, index=False)
        mlflow.log_artifact(str(reliability))
        mlflow.log_artifact(str(groups))
        mlflow.log_artifact(str(path), artifact_path="model")
