"""A single HTML file with the model's test results and location risk trends."""

import base64
import html
import io
import logging
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib.figure import Figure

from ops_platform.loader.warehouse import Warehouse
from ops_platform.risk import location, plots
from ops_platform.risk.bundle import ModelBundle
from ops_platform.risk.dataset import FEATURES, LABEL, load_slots, prepare
from ops_platform.risk.explain import LABELS, shap_values
from ops_platform.risk.models import DISPLAY_NAMES, alert_metrics, evaluate
from ops_platform.risk.train import performance_by_group

log = logging.getLogger(__name__)

SHAP_SAMPLE = 3000
TREND_WEEKS = 26

STYLE = """
body { font: 14px/1.5 system-ui, sans-serif; color: #191919; max-width: 980px;
       margin: 32px auto; padding: 0 16px; }
h1 { font-size: 22px; margin-bottom: 4px; }
h2 { font-size: 16px; margin-top: 32px; }
.muted { color: #666666; }
.charts { display: flex; flex-wrap: wrap; gap: 16px; }
img { max-width: 100%; }
table { border-collapse: collapse; margin: 8px 0; }
th, td { padding: 4px 12px; border-bottom: 1px solid #e6e6e6; text-align: left; }
th { color: #666666; font-weight: 600; }
"""


def _image(fig: Figure) -> str:
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=110)
    encoded = base64.b64encode(buffer.getvalue()).decode()
    return f'<img src="data:image/png;base64,{encoded}" alt="">'


HEADERS = {
    "model": "Model",
    "pr_auc": "PR-AUC",
    "brier": "Brier",
    "positive_rate": "Positive rate",
    "group_by": "By",
    "group": "Group",
    "slots": "Slots",
    "alert_rate": "Alert rate",
    "precision": "Precision",
    "recall": "Recall",
    "location_id": "Location",
    "risk_score": "Risk score",
    "is_elevated": "Elevated",
    "top_signals": "Top signals",
}


def _table(frame: pd.DataFrame) -> str:
    frame = frame.replace({True: "yes", False: ""}).rename(columns=HEADERS)
    return frame.to_html(index=False, float_format=lambda v: f"{v:.3f}", border=0)


def build(warehouse: Warehouse, bundle: ModelBundle, now: datetime) -> str:
    name = DISPLAY_NAMES[bundle.model_name]
    test = bundle.backtest
    y = test[LABEL].to_numpy(dtype=int)
    p = test["probability"].to_numpy()
    p_baseline = test["baseline"].to_numpy()

    summary = pd.DataFrame(
        [
            {"model": "Baseline (location and shift type rate)", **evaluate(y, p_baseline)},
            {"model": f"{name}, calibrated", **evaluate(y, p)},
        ]
    )
    alerts = alert_metrics(y, p, bundle.threshold)
    groups = performance_by_group(test, bundle.threshold)

    slots = load_slots(warehouse, closed=True)
    recent = slots[slots["shift_date"] >= bundle.calibration_start]
    sample = prepare(recent).sample(min(SHAP_SAMPLE, len(recent)), random_state=0)
    importance = pd.Series(
        np.abs(shap_values(bundle, sample)).mean(axis=0),
        index=[LABELS[f] for f in FEATURES],
    ).nlargest(12)

    weekly = location.score(location.load_weekly(warehouse))
    trend_start = weekly["week_start"].max() - pd.Timedelta(weeks=TREND_WEEKS)
    trend = weekly[weekly["week_start"] >= trend_start]
    latest = weekly[weekly["week_start"] == weekly["week_start"].max()]
    highest = latest.nlargest(3, "risk_score")["location_id"].tolist()
    latest_table = latest.sort_values("risk_score", ascending=False)[
        ["location_id", "risk_score", "is_elevated", "top_signals"]
    ]

    sections = [
        "<h1>Staffing risk report</h1>",
        f"<p class=muted>Model {bundle.version} ({html.escape(name)}),"
        f" generated {now:%Y-%m-%d %H:%M} UTC.</p>",
        "<h2>Shift understaffing model</h2>",
        f"<p>Results come from the backtest: {len(test)} closed slots from"
        f" {test['shift_date'].min()} that played no part in choosing, fitting or"
        " calibrating the backtest model. The deployed model was then fitted again on"
        f" slots before {bundle.calibration_start} and calibrated on the days since.</p>",
        _table(summary),
        f"<p>Alert threshold {bundle.threshold:.3f}, from the cost of a missed"
        " understaffed shift against a false alert. On the test slots it flags"
        f" {alerts['alert_rate']:.1%} of slots with precision {alerts['precision']:.1%}"
        f" and recall {alerts['recall']:.1%}.</p>",
        '<div class="charts">',
        _image(plots.reliability(y, p)),
        _image(plots.pr_curves(y, {"Baseline": p_baseline, name: p})),
        "</div>",
        "<h2>Performance by region and location size</h2>",
        _table(groups),
        "<h2>Top features</h2>",
        "<p class=muted>Deployed model, on slots since its calibration start.</p>",
        _image(plots.top_features(importance)),
        "<h2>Location risk</h2>",
        f"<p class=muted>Elevated at a score of {location.ELEVATED:g} or more.</p>",
        _image(plots.location_risk_trend(trend, highest, location.ELEVATED)),
        f"<h3>Week of {latest['week_start'].max():%Y-%m-%d}</h3>",
        _table(latest_table),
    ]
    body = "\n".join(sections)
    return (
        "<!DOCTYPE html><html lang=en><head><meta charset=utf-8>"
        f"<title>Staffing risk report</title><style>{STYLE}</style></head>"
        f"<body>{body}</body></html>"
    )


def write(warehouse: Warehouse, bundle: ModelBundle, path: Path, now: datetime) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build(warehouse, bundle, now))
    log.info("Wrote the report to %s", path)
    return path
