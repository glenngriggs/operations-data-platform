-- One row per location and week (Monday to Sunday), from the weekly staffing report,
-- with the week's slots, incidents and resident days alongside for the risk signals.

with reports as (
    select * from {{ ref('stg_staffing_events') }}
    where event_type = 'location_staffing_reported'
),

dates as (
    select date_day, week_start from {{ ref('dim_date') }}
),

slots as (
    select
        staffing.location_id,
        dates.week_start,
        count(*) as closed_slots,
        sum(case when staffing.is_understaffed then 1 else 0 end) as understaffed_slots,
        sum(staffing.scheduled_staff) as scheduled_staff,
        sum(staffing.call_outs) as call_outs,
        sum(staffing.worked_staff) as worked_staff,
        sum(staffing.agency_staff) as agency_staff,
        sum(staffing.worked_hours) as worked_hours,
        sum(staffing.overtime_hours) as overtime_hours
    from {{ ref('fct_shift_staffing') }} as staffing
    inner join dates on staffing.shift_date = dates.date_day
    where staffing.is_closed
    group by staffing.location_id, dates.week_start
),

incidents as (
    select incidents.location_id, dates.week_start, count(*) as incidents
    from {{ ref('fct_incidents') }} as incidents
    inner join dates on incidents.incident_date = dates.date_day
    group by incidents.location_id, dates.week_start
),

census as (
    select census.location_id, dates.week_start, sum(census.census) as resident_days
    from {{ ref('fct_census_daily') }} as census
    inner join dates on census.date_day = dates.date_day
    group by census.location_id, dates.week_start
)

select
    reports.location_id,
    reports.week_start,
    reports.headcount,
    reports.open_positions,
    reports.new_hires,
    reports.separations,
    reports.headcount + reports.separations - reports.new_hires as starting_headcount,
    coalesce(slots.closed_slots, 0) as closed_slots,
    coalesce(slots.understaffed_slots, 0) as understaffed_slots,
    coalesce(slots.scheduled_staff, 0) as scheduled_staff,
    coalesce(slots.call_outs, 0) as call_outs,
    coalesce(slots.worked_staff, 0) as worked_staff,
    coalesce(slots.agency_staff, 0) as agency_staff,
    coalesce(slots.worked_hours, 0) as worked_hours,
    coalesce(slots.overtime_hours, 0) as overtime_hours,
    slots.overtime_hours / nullif(slots.worked_hours, 0) as overtime_share,
    coalesce(incidents.incidents, 0) as incidents,
    coalesce(census.resident_days, 0) as resident_days
from reports
left join slots
    on reports.location_id = slots.location_id and reports.week_start = slots.week_start
left join incidents
    on reports.location_id = incidents.location_id and reports.week_start = incidents.week_start
left join census
    on reports.location_id = census.location_id and reports.week_start = census.week_start
