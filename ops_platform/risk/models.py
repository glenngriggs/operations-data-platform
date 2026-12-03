"""Baseline, candidate models, calibration and the alert threshold."""

import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import StandardScaler


class Baseline:
    """Historical understaffed rate for the same location and shift type."""

    def __init__(self, train: pd.DataFrame, label: str) -> None:
        self.overall = float(train[label].mean())
        self.rates = train.groupby(["location_id", "shift_type"])[label].mean().to_dict()

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        keys = zip(frame["location_id"], frame["shift_type"], strict=True)
        return np.array([self.rates.get(key, self.overall) for key in keys])


def fit_logistic(X: pd.DataFrame, y: pd.Series) -> Pipeline:
    model = make_pipeline(
        SimpleImputer(strategy="median"),
        StandardScaler(),
        LogisticRegression(max_iter=1000),
    )
    return model.fit(X, y)


def fit_lightgbm(X: pd.DataFrame, y: pd.Series, seed: int = 0) -> LGBMClassifier:
    # Small trees and a high minimum leaf size: there are only a few thousand positive
    # slots, and the effects are smooth.
    model = LGBMClassifier(
        n_estimators=300,
        learning_rate=0.03,
        num_leaves=15,
        min_child_samples=100,
        subsample=0.8,
        subsample_freq=1,
        colsample_bytree=0.8,
        random_state=seed,
        verbose=-1,
    )
    return model.fit(X, y)


CANDIDATES = {"logistic_regression": fit_logistic, "lightgbm": fit_lightgbm}
DISPLAY_NAMES = {"logistic_regression": "Logistic regression", "lightgbm": "LightGBM"}


def predict_raw(model: Pipeline | LGBMClassifier, X: pd.DataFrame) -> np.ndarray:
    return model.predict_proba(X)[:, 1]


class PlattCalibrator:
    """Logistic regression on the log-odds of the raw score.

    Fit on the validation set. Platt scaling has two parameters, so it is stable with a
    few hundred positives where isotonic regression would overfit.
    """

    def __init__(self, raw: np.ndarray, y: np.ndarray) -> None:
        self._model = LogisticRegression(C=1e6).fit(_logit(raw), y)

    def __call__(self, raw: np.ndarray) -> np.ndarray:
        return self._model.predict_proba(_logit(raw))[:, 1]


def _logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p)).reshape(-1, 1)


def alert_threshold(cost_missed: float, cost_false_alert: float) -> float:
    """Alert when the expected cost of not alerting is higher than alerting.

    With calibrated probabilities that is p * cost_missed > (1 - p) * cost_false_alert.
    """
    return cost_false_alert / (cost_false_alert + cost_missed)


def evaluate(y: np.ndarray, p: np.ndarray) -> dict[str, float]:
    return {
        "pr_auc": float(average_precision_score(y, p)),
        "brier": float(brier_score_loss(y, p)),
        "positive_rate": float(np.mean(y)),
    }


def alert_metrics(y: np.ndarray, p: np.ndarray, threshold: float) -> dict[str, float]:
    alerts = p >= threshold
    caught = int(np.sum(alerts & (y == 1)))
    return {
        "alert_rate": float(np.mean(alerts)),
        "precision": caught / max(int(np.sum(alerts)), 1),
        "recall": caught / max(int(np.sum(y)), 1),
    }
