"""Static charts for MLflow and the HTML report."""

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from sklearn.calibration import calibration_curve  # noqa: E402
from sklearn.metrics import precision_recall_curve  # noqa: E402

# Fixed order, so a series keeps its color across charts.
SERIES = ["#257de0", "#f47230", "#00b894"]
TEXT = "#191919"
MUTED = "#666666"
GRID = "#e6e6e6"

plt.rcParams.update(
    {
        "axes.edgecolor": GRID,
        "axes.labelcolor": MUTED,
        "axes.titlecolor": TEXT,
        "axes.titlesize": 11,
        "axes.titleweight": "bold",
        "axes.titlelocation": "left",
        "axes.grid": True,
        "axes.axisbelow": True,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "grid.color": GRID,
        "grid.linewidth": 0.8,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "font.size": 9,
        "legend.frameon": False,
        "lines.linewidth": 2,
    }
)


def reliability(y: np.ndarray, p: np.ndarray, bins: int = 10) -> Figure:
    # Quantile bins: most slots have a low probability, so equal-width bins would
    # leave the upper range nearly empty.
    observed, predicted = calibration_curve(y, p, n_bins=bins, strategy="quantile")
    fig, ax = plt.subplots(figsize=(4.6, 4))
    top = max(float(predicted.max()), float(observed.max())) * 1.1
    ax.plot([0, top], [0, top], color=MUTED, linewidth=1, linestyle="--", label="Perfect")
    ax.plot(predicted, observed, color=SERIES[0], marker="o", markersize=5, label="Model")
    ax.set(xlim=(0, top), ylim=(0, top), xlabel="Predicted probability", ylabel="Observed rate")
    ax.set_title("Reliability, test set")
    ax.legend(loc="upper left")
    fig.tight_layout()
    return fig


def pr_curves(y: np.ndarray, scores: dict[str, np.ndarray]) -> Figure:
    fig, ax = plt.subplots(figsize=(4.6, 4))
    for color, (name, p) in zip(SERIES, scores.items(), strict=False):
        precision, recall, _ = precision_recall_curve(y, p)
        ax.plot(recall, precision, color=color, label=name)
    ax.axhline(y.mean(), color=MUTED, linewidth=1, linestyle="--", label="Positive rate")
    ax.set(xlim=(0, 1), ylim=(0, 1.02), xlabel="Recall", ylabel="Precision")
    ax.set_title("Precision and recall, test set")
    ax.legend(loc="upper right")
    fig.tight_layout()
    return fig


def top_features(importance: pd.Series) -> Figure:
    importance = importance.sort_values()
    fig, ax = plt.subplots(figsize=(5.5, 0.28 * len(importance) + 0.8))
    ax.barh(importance.index, importance.to_numpy(), color=SERIES[0], height=0.6)
    ax.grid(axis="y", visible=False)
    ax.set_xlabel("Mean |SHAP| (log-odds)")
    ax.set_title("What drives the score")
    fig.tight_layout()
    return fig


def location_risk_trend(weekly: pd.DataFrame, locations: list[str], elevated: float) -> Figure:
    fig, ax = plt.subplots(figsize=(7.5, 3.4))
    for color, location in zip(SERIES, locations, strict=False):
        rows = weekly[weekly["location_id"] == location]
        ax.plot(rows["week_start"], rows["risk_score"], color=color, label=location)
    ax.axhline(elevated, color=MUTED, linewidth=1, linestyle="--", label="Elevated")
    ax.set_ylabel("Risk score (mean positive z)")
    ax.set_title("Weekly location risk, highest-risk locations this week")
    ax.legend(loc="upper left", ncols=4)
    fig.autofmt_xdate()
    fig.tight_layout()
    return fig
