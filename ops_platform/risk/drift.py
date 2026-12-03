"""Population stability of model inputs, and the rule for when to retrain."""

import logging
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from ops_platform.risk.bundle import ModelBundle
from ops_platform.risk.dataset import NUMERIC

log = logging.getLogger(__name__)

# Calendar inputs change with the season by design; a shift in them is not drift.
DRIFT_FEATURES = [f for f in NUMERIC if f not in ("day_of_week", "month")]
BINS = 10


def psi(
    expected: pd.Series, actual: pd.Series, weights: pd.Series | None = None, bins: int = BINS
) -> float:
    """Population stability index over the reference's quantile bins.

    weights reweights the reference rows. Missing values get their own bin, so a
    feature that starts arriving empty shows up.
    """
    if weights is None:
        weights = pd.Series(1.0, index=expected.index)
    present = expected.notna()
    edges = np.unique(_weighted_quantiles(expected[present], weights[present], bins))
    edges[0], edges[-1] = -np.inf, np.inf

    def shares(values: pd.Series, w: pd.Series) -> np.ndarray:
        known = values.notna()
        counts = np.histogram(values[known], bins=edges, weights=w[known])[0]
        counts = np.append(counts, w[~known].sum())
        return np.clip(counts / max(w.sum(), 1e-9), 1e-4, None)

    e = shares(expected, weights)
    a = shares(actual, pd.Series(1.0, index=actual.index))
    return float(np.sum((a - e) * np.log(a / e)))


def _weighted_quantiles(values: pd.Series, weights: pd.Series, bins: int) -> np.ndarray:
    order = np.argsort(values.to_numpy())
    cumulative = np.cumsum(weights.to_numpy()[order])
    targets = np.linspace(0, cumulative[-1], bins + 1)
    positions = np.searchsorted(cumulative, targets).clip(0, len(values) - 1)
    return values.to_numpy()[order][positions]


def season_weights(reference_months: pd.Series, recent_months: pd.Series) -> pd.Series:
    """Weights that give each month the same share of the reference as of recent slots.

    Staffing rates are seasonal, so recent weeks are compared with training slots from
    the same time of year, in the same mix: three days of December count as three days.
    """
    recent_share = recent_months.value_counts(normalize=True)
    reference_share = reference_months.value_counts(normalize=True)
    ratio = (recent_share / reference_share).fillna(0)
    return reference_months.map(ratio).fillna(0)


@dataclass(frozen=True)
class DriftDecision:
    retrain: bool
    reason: str
    psi: dict[str, float]


def check(
    bundle: ModelBundle | None,
    recent: pd.DataFrame,
    now: datetime,
    max_psi: float,
    max_age_days: int,
) -> DriftDecision:
    if bundle is None:
        return DriftDecision(True, "no model has been trained", {})
    if recent.empty:
        return DriftDecision(False, "no recent slots to compare", {})
    reference = bundle.reference
    weights = season_weights(reference["month"], recent["month"])
    if weights.sum() == 0:
        # Training covered none of these months; compare with the whole year instead.
        weights = None
    scores = {f: psi(reference[f], recent[f], weights) for f in DRIFT_FEATURES}
    worst = max(scores, key=scores.get)
    age = (now - bundle.trained_at).days
    if scores[worst] > max_psi:
        return DriftDecision(True, f"PSI of {worst} is {scores[worst]:.3f} > {max_psi}", scores)
    if age > max_age_days:
        return DriftDecision(True, f"model is {age} days old > {max_age_days}", scores)
    return DriftDecision(
        False, f"highest PSI is {worst} at {scores[worst]:.3f}; model is {age} days old", scores
    )
