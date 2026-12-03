# Synthetic Data

Everything the generator produces is synthetic. This page describes the staffing part of
the simulation, because the staffing risk model is trained on it and its results should
be checked against effects that were put there on purpose.

## Staffing slots

Direct care is planned in slots: one per location, day and shift type.

| Shift type | Hours (UTC) | Required staff |
|---|---|---|
| day | 07:00 to 15:00 | one per 3 residents |
| evening | 15:00 to 23:00 | one per 3 residents |
| overnight | 23:00 to 07:00 | one per 5 residents |

A slot goes through three steps, each an event on the `ops.staffing` topic:

1. **Published** (`shift_scheduled`), 7 days before the shift: required staff from the
   census that day, and scheduled staff from the roster. A location short of staff
   cannot schedule every position.
2. **Worked**: each scheduled person may call out. Gaps are then covered by the
   location's own staff on overtime, or by agency staff, or left open.
3. **Closed** (`shift_staffing_closed`), 30 minutes after the scheduled end: required,
   scheduled, call-outs, overtime cover, agency staff, staff who worked, hours worked and
   overtime hours.

A slot is **understaffed** when fewer people worked it than it required.

Every Monday each location reports its week (`location_staffing_reported`): direct care
headcount, open positions against a target of twice its capacity, new hires and
separations. Separations and hires are applied at the report.

Individual staff work shifts under the same rules as before (no overlaps, 8 hours of rest),
and agency staff get one-off `AGY-` IDs. Nothing in the data or the model describes how
an individual behaves; every rate below applies to everyone the same way.

## Effects with a known direction

Each effect below raises the chance of an understaffed slot. The values are in
`ops_platform/generator/staffing.py`.

| Effect | How it works | Size |
|---|---|---|
| Overnight shifts | Higher call-out rate, and fewer people will cover at short notice | Call-outs x2.2, overtime cover 25% instead of 45% |
| Evening shifts | Slightly higher call-out rate | Call-outs x1.2 |
| Weekends | Higher call-out rate, and agency staff are harder to get | Call-outs x1.35, agency 35% instead of 55% |
| Holidays | Same as weekends, stronger on call-outs (holidays seed) | Call-outs x1.8, agency 35% |
| Winter illness season | Call-outs rise from late autumn, peak in mid-January, and are back to normal by spring | Call-outs up to x1.9 |
| High recent overtime | The location's overtime share over the last 14 days raises call-outs and separations | Both x(1 + 4 x overtime share) |
| High turnover | Each location has its own weekly separation rate (0.3% to 2% of staff); new hires call out more in their first 8 weeks | Call-outs x1.3 for new hires |
| Many open positions | Once headcount falls below 85% of target, some positions cannot be scheduled at all | Schedule gap before the shift |

The base call-out rate is 4% per scheduled shift, capped at 60%. Open positions are
filled at a 20% chance per position per week.

From one 2-year run (seed 42) the understaffed rate was about 6% overall, 9% overnight
against 4% on day shifts, 8% at weekends against 5% on weekdays, 10% on holidays, and 9%
in midwinter against 5% in summer. The generator tests check these directions on every
run.

## Volume

The default seed and 12 locations produce about 77,000 events a year, most of them
individual shift starts and ends, and about 13,000 staffing slots a year. A two-year
backfill is `python -m ops_platform.backfill --days 730`.
