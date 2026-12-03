"""SHAP values and the plain-language reasons attached to each scored slot."""

import calendar
import warnings

import numpy as np
import pandas as pd
import shap
from sklearn.pipeline import Pipeline

from ops_platform.risk.bundle import ModelBundle
from ops_platform.risk.dataset import FEATURES, prepare

LABELS = {
    "required_staff": "staff required",
    "scheduled_staff": "staff scheduled",
    "schedule_gap": "positions not scheduled",
    "call_out_rate_28d": "recent call-out rate",
    "understaffed_rate_28d": "recent understaffed rate",
    "agency_share_28d": "recent agency share",
    "overtime_share_14d": "recent overtime share",
    "type_understaffed_rate_56d": "understaffed rate for this shift type",
    "open_positions": "open positions",
    "open_position_rate": "open position rate",
    "turnover_rate_28d": "recent turnover",
    "day_of_week": "day of week",
    "month": "month",
    "is_weekend": "weekend",
    "is_holiday": "holiday",
    "is_winter": "winter season",
    "shift_type_day": "day shift",
    "shift_type_evening": "evening shift",
    "shift_type_overnight": "overnight shift",
}


def shap_values(bundle: ModelBundle, X: pd.DataFrame) -> np.ndarray:
    """Contributions to the raw model's log-odds, one column per feature."""
    model = bundle.model
    if isinstance(model, Pipeline):
        transform, linear = model[:-1], model[-1]
        explainer = shap.LinearExplainer(linear, transform.transform(bundle.reference))
        return np.asarray(explainer.shap_values(transform.transform(X)))
    with warnings.catch_warnings():
        # SHAP warns on every call that LightGBM output is a list; handled below.
        warnings.simplefilter("ignore", UserWarning)
        values = shap.TreeExplainer(model).shap_values(X)
    if isinstance(values, list):
        values = values[1]
    return np.asarray(values)


def describe(feature: str, value: float) -> str:
    label = LABELS[feature]
    if feature.startswith(("is_", "shift_type_")):
        return label
    if np.isnan(value):
        return f"{label} (no history)"
    if feature == "day_of_week":
        return calendar.day_name[int(value) - 1]
    if feature == "month":
        return calendar.month_name[int(value)]
    if feature.endswith(("_rate_28d", "_share_28d", "_share_14d", "_rate_56d", "_rate")):
        return f"{label} {value:.0%}"
    return f"{label} {value:g}"


def top_reasons(bundle: ModelBundle, frame: pd.DataFrame, n: int = 3) -> list[list[str]]:
    """The features that pushed each slot's risk up the most."""
    X = prepare(frame)
    values = shap_values(bundle, X)
    reasons = []
    for row, contributions in zip(X.itertuples(index=False), values, strict=True):
        ranked = [
            describe(FEATURES[i], row[i])
            for i in np.argsort(-contributions)
            if contributions[i] > 0 and _applies(FEATURES[i], row[i])
        ]
        reasons.append(ranked[:n])
    return reasons


def _applies(feature: str, value: float) -> bool:
    # A flag that is off can raise the score (not a day shift, for instance), but
    # "day shift" would read as the opposite; only flags that are on are named.
    return value == 1 if feature.startswith(("is_", "shift_type_")) else True
