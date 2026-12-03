# KPI Definitions

These are the definitions behind the three headline KPIs, written so each can be built
as a Power BI measure on the marts without extra modeling. All dates are UTC days.

## Model

Import the six marts tables and create these relationships, all one-to-many and single
direction from the dimension to the fact:

| From | To |
|---|---|
| `dim_date[date_day]` | `fct_census_daily[date_day]` |
| `dim_date[date_day]` | `fct_shift_coverage[date_day]` |
| `dim_date[date_day]` | `fct_incidents[incident_date]` |
| `dim_location[location_id]` | `fct_census_daily[location_id]`, `fct_shift_coverage[location_id]`, `fct_incidents[location_id]` |
| `dim_staff_role[role_id]` | `fct_shift_coverage[role_id]` |
| `dim_date[date_day]` | `fct_shift_staffing[shift_date]`, `fct_location_staffing_weekly[week_start]` |
| `dim_location[location_id]` | `fct_shift_staffing[location_id]`, `fct_location_staffing_weekly[location_id]` |

Mark `dim_date` as the date table on `date_day`. Because every fact joins to the same
date and location dimensions, a slicer on region or month filters all three KPIs the same
way.

## Base measures

```dax
Resident Days = SUM ( fct_census_daily[census] )
Capacity Days = SUM ( fct_census_daily[capacity] )
Scheduled Hours = SUM ( fct_shift_coverage[scheduled_hours] )
Worked Hours = SUM ( fct_shift_coverage[worked_hours] )
Incidents = COUNTROWS ( fct_incidents )
```

## Occupancy rate

**Definition:** resident days divided by capacity days over the selected period and
locations.

- A resident day is one resident present at a location at the end of a day (midnight
  census). A resident admitted and discharged on the same day counts zero; a resident
  transferred during a day counts once, at the new location.
- A capacity day is one unit of capacity at an open location for one day. Days before a
  location's `opened_on` are not in the fact.
- Always divide the sums. Averaging daily rates would weight a location with capacity 4
  the same as one with capacity 6.

```dax
Occupancy Rate = DIVIDE ( [Resident Days], [Capacity Days] )
```

SQL equivalent: `sum(census) / sum(capacity)` from `fct_census_daily`.

## Staffing coverage

**Definition:** worked hours divided by scheduled hours over the selected period,
locations and roles, counting completed shifts only.

- Scheduled hours run from `scheduled_start` to `scheduled_end` on the `shift_started`
  event. Worked hours run from the `shift_started` event to the `shift_ended` event.
- A shift belongs to the day of its scheduled start, so an overnight shift counts fully
  toward the day it began.
- Shifts that have started but not ended are left out of both numbers until they end.
- Above 100% means people worked longer than scheduled (late finishes, overtime). Below
  100% means late starts or early departures. Shifts nobody showed up for are not in the
  event stream, so this measures hours against scheduled shifts that were started, not
  against a staffing plan.

```dax
Staffing Coverage = DIVIDE ( [Worked Hours], [Scheduled Hours] )
```

SQL equivalent: `sum(worked_hours) / sum(scheduled_hours)` from `fct_shift_coverage`.

## Incident rate per 1,000 resident days

**Definition:** incidents reported in the period divided by resident days in the same
period, times 1,000.

- Incidents are counted by `incident_date`, the UTC date the incident happened.
- The denominator is the same resident days as in occupancy, so the rate is comparable
  across locations of different sizes and periods of different lengths.
- Filter on `fct_incidents[severity]` or `fct_incidents[is_serious]` to get the rate for a
  subset; the denominator does not change.

```dax
Incident Rate per 1,000 Resident Days = DIVIDE ( [Incidents] * 1000, [Resident Days] )
```

SQL equivalent: `count(*) * 1000.0 / sum(census)` over the same locations and dates.

Because `dim_staff_role` only relates to `fct_shift_coverage`, a role slicer does not
filter occupancy or incident rate. That is intended: incidents and census do not belong
to a role.

## Staffing KPIs

These come from `fct_shift_staffing`, one row per direct care slot (location, date and
shift type). Each uses **closed slots only**: a slot that has not happened yet has no
outcome. Filter with `fct_shift_staffing[is_closed] = TRUE` in each measure, as below.

```dax
Closed Slots = CALCULATE ( COUNTROWS ( fct_shift_staffing ), fct_shift_staffing[is_closed] = TRUE () )
```

### Understaffed shift rate

**Definition:** closed slots where fewer people worked than the slot required, divided by
closed slots.

- Required staff is fixed when the slot is published, 7 days ahead, from the census then.
- Everyone who worked counts: scheduled staff who showed up, own staff on overtime cover,
  and agency staff.

```dax
Understaffed Shift Rate =
DIVIDE (
    CALCULATE ( COUNTROWS ( fct_shift_staffing ), fct_shift_staffing[is_understaffed] = TRUE () ),
    [Closed Slots]
)
```

SQL equivalent: `avg(case when is_understaffed then 1.0 else 0 end)` over closed slots.

### Call-out rate

**Definition:** call-outs divided by scheduled staff, over closed slots.

- A call-out is a scheduled person who did not work the slot, for any reason, including
  someone who left before the shift came round.
- The denominator is scheduled staff, not required staff, so positions that were never
  scheduled do not count as call-outs.

```dax
Call-out Rate =
DIVIDE (
    CALCULATE ( SUM ( fct_shift_staffing[call_outs] ), fct_shift_staffing[is_closed] = TRUE () ),
    CALCULATE ( SUM ( fct_shift_staffing[scheduled_staff] ), fct_shift_staffing[is_closed] = TRUE () )
)
```

SQL equivalent: `sum(call_outs) / sum(scheduled_staff)` over closed slots.

### Agency share

**Definition:** agency staff divided by everyone who worked, over closed slots.

```dax
Agency Share =
DIVIDE ( SUM ( fct_shift_staffing[agency_staff] ), SUM ( fct_shift_staffing[worked_staff] ) )
```

`worked_staff` is null on upcoming slots, so both sums already cover closed slots only.

SQL equivalent: `sum(agency_staff) / sum(worked_staff)`.

For weekly views by location, `fct_location_staffing_weekly` has the same numerators and
denominators already summed per week, plus turnover (`separations /
starting_headcount`) and overtime share (`overtime_hours / worked_hours`). Divide the
sums there too rather than averaging weekly rates.
