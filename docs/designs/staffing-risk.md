# Staffing Risk

## Problem

A slot (one location, one date, one shift type) is understaffed when fewer people work it
than it requires. Schedules are published a week ahead. By the time a slot is short,
the options are expensive: overtime, agency staff, or running short. A week ahead, the
same slot can still be fixed cheaply by scheduling one more person, or by lining up
cover in advance.

This adds two scores:

1. **Shift understaffing risk.** For each published slot, the probability it ends up
   understaffed, an alert flag, and the reasons.
2. **Weekly location risk.** For each location and week, whether its staffing signals
   are worse than usual, and which ones.

Both are written back to the warehouse, served over an API, and shown in an HTML report.

## Non-goals

- **No scoring or ranking of individual employees.** The model works on slots and
  locations, never on people. The decision it supports is "does this slot need more
  cover", which does not need a person-level prediction. A per-person call-out score
  would mostly measure illness, caregiving and protected leave. It would invite being
  used to discipline or screen people, which is unfair to them and a legal risk for
  the company. Per-person history is also too sparse to predict well. The staffing
  events carry only counts per slot, so the data to build one is not collected. Staff
  IDs still appear on shift events for coverage reporting, and no model reads them.
- No automatic schedule changes. The score informs a scheduler; it does not act.

## Data

The generator publishes each direct care slot 7 days ahead (`shift_scheduled`), reports
how it was staffed after it ends (`shift_staffing_closed`), and reports each
location's headcount, open positions, hires and separations weekly
(`location_staffing_reported`). The effects and their directions are in
[docs/data.md](../data.md).

dbt builds `fct_shift_staffing` (one row per slot) and `fct_location_staffing_weekly`
(one row per location and week) in the marts. The model's inputs live in a separate
`features` schema, so they can change with the model without breaking reports.

## Shift understaffing model

### Prediction time and label

The prediction time is when the slot is published, 7 days before it starts. That is
the earliest moment the slot exists and the latest moment fixing it is cheap. The label
is `worked_staff < required_staff`, known when the slot closes.

### Features without leakage

`feat_location_history` computes each location's history as of midnight on each date:
call-out rate, understaffed rate, agency share and overtime share over the last 14–28
days, the understaffed rate for the shift type over 56 days, and the latest weekly
open positions and turnover. Every window filters on when an outcome was **reported**
(`closed_at`, the report's `occurred_at`), not on the shift date. An overnight slot
dated yesterday only closes at 07:30 today; filtering on its date would leak.

`feat_shift_risk` joins each slot to the history as of its publish date, plus the
calendar (weekday, weekend, holiday, month, winter) and the slot as published (required
staff, scheduled staff, the gap).

`tests/test_feature_leakage.py` builds two warehouses from the same events. The second
holds only what was known at a cutoff, and its later weekly reports carry different
numbers. Every slot published by the cutoff must get identical features in both. The
test was checked against two planted leaks, filtering on shift date and reading a
report from the prediction time itself, and it fails on both.

### Splits and baseline

Splits are by shift date, so every slot on a date lands in one part: the oldest 65% of
days train, the next 15% validate, the newest 20% test. The first 56 days of data are
dropped, because their rolling windows are not yet full.

The baseline is the training-period understaffed rate for the same location and shift
type.

### Candidates, choice and calibration

Logistic regression (median imputation, scaling) and LightGBM (shallow trees, a large
minimum leaf) are both trained. The one with the higher validation PR-AUC is chosen,
and the test set plays no part in the choice. PR-AUC is the ranking measure because
positives are rare (about 6%) and alerts are what matter.

The chosen model is calibrated with Platt scaling on the validation set. It has two
parameters, so it stays stable with a few hundred positives, where isotonic regression
would overfit. Brier score and a reliability plot check the calibration.

The backtest above measures the recipe. The deployed model is then fitted again with
the same recipe on everything except the newest 15% of days, which calibrate it. That
way it has seen recent staffing. The reported metrics are the backtest's, stored in
the bundle with the test slots, because the deployed model has seen those days.

### Alert threshold

With calibrated probabilities, alerting is worth it when `p × cost_missed > (1 − p) ×
cost_false_alert`, so the threshold is `cost_false_alert / (cost_false_alert +
cost_missed)`. The defaults assume a missed understaffed slot costs 10 times a false
alert (a call to line up cover that turns out not to be needed). That gives a threshold
of 0.091. Both costs are environment variables.

### Explanations

SHAP values come from TreeExplainer for LightGBM and LinearExplainer for logistic
regression. Each scored slot gets up to three reasons: the inputs that raised its score
most. Flags are named only when they are on. "Not a day shift" can raise a score, but
listing "day shift" as a reason would read as the opposite.

## Location risk

Six weekly signals per location: call-out rate, understaffed rate, agency share,
overtime share, turnover and open position rate. Each is the location's rate over the
last 4 weeks, as a z-score against the network's weekly rates over the 12 weeks before.
The score is the mean of the positive z-scores. A location is elevated at 1 or more.

Two versions were compared on the 2-year seed 42 data. The measure was Spearman
correlation with the location's understaffed rate over the next 4 weeks:

| Version | Spearman |
|---|---|
| Each signal against the location's own previous 12 weeks | −0.09 to 0.18 per signal; weeks flagged elevated were not followed by more understaffing |
| 4-week rates against the network baseline | 0.33 |

The first reacted to one bad week, which tends to revert. It also treated a location
that is always short as normal.

An anomaly model was tried and not kept. An isolation forest on the same z-scores was
fitted on the first half of the weeks and scored on the second half. It reached 0.31
against 0.39 for the z-score. It did not help, and z-scores explain themselves.

## Drift and retraining

The weekly DAG computes the PSI of each history feature over the last 91 days, against
the data the deployed model was fitted to. Calendar features are left out, because
they change with the season by design.

Two choices came from measurement:

- **The reference is reweighted so each month counts as much as in the recent
  window.** Staffing is seasonal, so comparing November with a whole year always
  looks like drift. Without the weights, windows inside the training period had a
  median max-PSI of 0.4 to 1.0.
- **The window is 91 days.** With 28 days, the rolling features hold so few
  independent values that PSI swings with noise. The 90th percentile was 0.81 even
  inside the training period.

With both choices, windows inside the fit period had a max-PSI median of 0.07, never
above 0.17. Windows after it reached 0.25 about three months later.

The rule is to retrain when any feature's PSI is above 0.25, when the model is more
than 90 days old, or when no model exists. The drift command exits 99 otherwise, and
Airflow marks the task skipped, which skips the retrain.

## Integration

- **Write-back.** `ml.shift_risk` gets a row per upcoming slot per model version, with
  `model_version` and `scored_at`. It is appended, so the table keeps what each version
  said and when. `ml.location_risk_weekly` is rewritten each run. dbt creates both
  tables in an `on-run-start` hook and tests them as sources, so the column contract
  lives next to its tests. A `dbt build` before the first scoring run still passes.
- **Warehouse access.** The model reads and writes through the loader's `Warehouse`
  interface, which gained `read_frame` and `write_frame`. On Snowflake it signs in as
  the transformer.
- **Serving.** The score step also writes a small DuckDB snapshot holding the latest
  history per location and shift type, the holidays, the locations and the latest
  location risk. The API reads only that and the saved model. It never takes the
  warehouse lock and needs no warehouse credentials.
- **Airflow.** The hourly DAG builds `features` after the marts, then scores, then
  tests the scores. A score run with no saved model trains one first. The weekly DAG
  checks drift, retrains, rescores and writes the report. Every warehouse task in both
  DAGs runs in a one-slot pool, because DuckDB allows one writer.
- **Tracking.** Each training run logs to an MLflow file store: parameters, metrics,
  the reliability plot, performance by group and the model file. The bundle is saved
  as `staffing-risk-<version>.joblib`, with `LATEST` naming the deployed version. The
  version is the training time in UTC.
