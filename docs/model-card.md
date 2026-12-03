# Model Card: Shift Understaffing Risk

## Summary

| | |
|---|---|
| Predicts | Probability that a direct care slot (location, date, shift type) ends with fewer staff working than it requires |
| Prediction time | When the slot is published, 7 days before it starts |
| Unit | A slot. Never an employee: see [the design doc](designs/staffing-risk.md#non-goals) |
| Model | LightGBM or logistic regression, whichever has the higher validation PR-AUC, with Platt calibration |
| Output | Calibrated probability, alert flag, up to three reasons |
| Alert threshold | 0.091, from a missed understaffed slot costing 10 times a false alert |
| Data | Synthetic, from the seeded generator. No real people or organizations |

## Intended Use

- Help a scheduler find slots in next week's schedule that are likely to come up short,
  while there is still time to add cover cheaply
- Compare locations by how often their slots are at risk

Not for:

- Judging, ranking or disciplining individual staff. The model has no person-level
  inputs, and its outputs must not be joined back to individual staff
- Deciding staffing levels without a person reviewing them
- Real operations without retraining and reevaluation on real data. Every number here
  comes from synthetic data

## Training Data

Slots from `features.feat_shift_risk`, built by dbt. The figures below come from a
2-year backfill with seed 42: 26,268 closed slots across 12 locations in 3 regions, of
which 6.5% were understaffed.

- The first 56 days are dropped, because their rolling history windows are not yet full
- The backtest trains on the oldest 65% of the remaining days, validates and calibrates
  on the next 15%, and tests on the newest 20% (4,812 slots, July 22 to December 2,
  2026)
- The deployed model is then fitted again on all days before August 24, 2026, and
  calibrated on the days since

Inputs:

- Slot as published: required staff, scheduled staff, and the gap between them
- Calendar: weekday, weekend, holiday, month, winter
- Shift type
- The location's history, as of the prediction date:
  - 28-day call-out rate, understaffed rate and agency share
  - 14-day overtime share
  - 56-day understaffed rate for the shift type
  - latest open positions and open position rate
  - 28-day turnover

Region and location size are kept out of the inputs and used only to check performance.

## Performance

Backtest test set, 5.55% positive:

| Model | PR-AUC | Brier |
|---|---|---|
| Baseline: training rate for the same location and shift type | 0.088 | 0.0521 |
| Logistic regression, uncalibrated | 0.124 | 0.0515 |
| LightGBM, uncalibrated | 0.121 | 0.0514 |
| **LightGBM, calibrated (chosen)** | **0.121** | **0.0511** |

LightGBM was chosen on validation PR-AUC (0.110 against 0.107). Logistic regression
scored slightly higher on test, so the two are close, and either is a reasonable
choice. Both beat the baseline's PR-AUC by about 40% (0.121 against 0.088). The Brier gain is small,
because most slots have a low probability whatever the model.

At the 0.091 threshold, the model alerts on 10.6% of test slots. 14.2% of those are
understaffed, about 2.6 times the base rate, and the alerts catch 27.0% of understaffed
slots.

Calibration on the test set, deciles of predicted probability:

| Predicted | 0.021 | 0.028 | 0.032 | 0.036 | 0.042 | 0.048 | 0.055 | 0.063 | 0.079 | 0.139 |
|---|---|---|---|---|---|---|---|---|---|---|
| Observed | 0.023 | 0.033 | 0.029 | 0.035 | 0.035 | 0.048 | 0.040 | 0.071 | 0.098 | 0.143 |

The upper deciles run slightly under, so the model understates risk a little there.

### By region and location size

| Group | Slots | Positive rate | PR-AUC | Brier | Alert rate | Precision | Recall |
|---|---|---|---|---|---|---|---|
| Region MW | 1,604 | 5.2% | 0.127 | 0.048 | 9.0% | 16.0% | 27.7% |
| Region NE | 1,604 | 5.2% | 0.142 | 0.048 | 10.5% | 13.6% | 27.4% |
| Region SE | 1,604 | 6.2% | 0.124 | 0.057 | 12.2% | 13.3% | 26.0% |
| Small (capacity 4) | 1,604 | 4.4% | 0.094 | 0.041 | 2.9% | 17.0% | 11.4% |
| Medium (5) | 1,604 | 4.9% | 0.111 | 0.046 | 7.5% | 12.5% | 19.0% |
| Large (6) | 1,604 | 7.4% | 0.167 | 0.066 | 21.3% | 14.4% | 41.5% |

Regions perform about the same. Size matters more. Large locations need more staff per
slot, have more ways to come up short and more understaffed slots, and get most of the
alerts. Small locations get few alerts, and the alerts catch only 11% of their
understaffed slots. A single threshold treats every missed slot as equally costly, so
this follows from the base rates. It is not a bug, but a scheduler at a small location
should not read "no alert" as "no risk". A per-size threshold is the fix if that
matters.

### What drives the score

By mean |SHAP| for the deployed model:

1. Overnight shift
2. Day of week
3. Recent overtime share
4. Day shift (lower risk)
5. Staff required
6. Recent agency share and call-out rate
7. Shift type's recent understaffed rate
8. Winter

A slot published with a position unfilled is the strongest single reason when it
happens. It is rare, so it ranks lower on average.

These match the effects built into the generator ([docs/data.md](data.md)): overnight,
weekends, holidays, winter, high overtime and open positions all raise risk.

## Limitations

- **Synthetic data.** The model recovers effects that were built in. Real call-outs
  have causes the generator does not have (weather, local illness, pay periods), and
  the ranking quality on real data is unknown until it is measured there
- **Modest ranking.** Most understaffing in the generator comes from random call-outs
  on the day, which nothing a week ahead can see. A PR-AUC of 0.12 against a 5.5% base
  rate is real lift, but most understaffed slots get no alert
- **Holidays.** Only two holidays (72 slots) fall in the test period, too few to measure separately
- **New locations.** A location with no history gets missing history features, which
  logistic regression fills with the training median and LightGBM routes on its own

## Monitoring and Retraining

- Weekly PSI on the history features over the last 91 days, against the fit data
  reweighted to the same month mix. Retrain when any feature's PSI is above 0.25, or
  when the model is more than 90 days old. How these were chosen is in the design doc
- Every training run is logged to MLflow with its metrics, the reliability plot and the
  performance by group
- Each model is saved as `staffing-risk-<version>.joblib`, and every score row carries
  its model version, so a score can always be traced to the model that made it

## Location Risk

A rules-based score, not a trained model. The method and how it was chosen are in [the
design doc](designs/staffing-risk.md#location-risk). On the same data:

- 3.6% of location weeks were elevated
- Those weeks were followed by a 4-week understaffed rate of 8.2%, against 6.3% for
  the others
- The score's Spearman correlation with the next 4 weeks' understaffed rate was 0.33
