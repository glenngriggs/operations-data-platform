-- What was known about each location and shift type at midnight on as_of_date. Every
-- window ends before that moment and filters on when an outcome was reported
-- (closed_at), not on the shift date: an overnight slot dated yesterday is only known
-- at 07:30 today.

with slots as (
    select * from {{ ref('fct_shift_staffing') }}
    where is_closed
),

reports as (
    select location_id, occurred_at as reported_at, headcount, open_positions, separations
    from {{ ref('stg_staffing_events') }}
    where event_type = 'location_staffing_reported'
),

bounds as (
    select
        min(cast(published_at as date)) as first_day,
        max(cast(published_at as date)) as last_day
    from {{ ref('fct_shift_staffing') }}
),

location_days as (
    select
        locations.location_id,
        dates.date_day as as_of_date,
        cast(dates.date_day as timestamp) as as_of_at
    from {{ ref('dim_date') }} as dates
    cross join bounds
    cross join {{ ref('dim_location') }} as locations
    where dates.date_day between bounds.first_day and bounds.last_day
),

location_window as (
    select
        location_days.location_id,
        location_days.as_of_date,
        sum(slots.call_outs) * 1.0 / nullif(sum(slots.scheduled_staff), 0)
            as call_out_rate_28d,
        avg(case when slots.is_understaffed then 1.0 else 0.0 end) as understaffed_rate_28d,
        sum(slots.agency_staff) * 1.0 / nullif(sum(slots.worked_staff), 0)
            as agency_share_28d,
        sum(case when slots.closed_at >= {{ dbt.dateadd('day', -14, 'location_days.as_of_at') }}
            then slots.overtime_hours end)
        / nullif(sum(case when slots.closed_at >= {{ dbt.dateadd('day', -14, 'location_days.as_of_at') }}
            then slots.worked_hours end), 0) as overtime_share_14d
    from location_days
    left join slots
        on location_days.location_id = slots.location_id
        and slots.closed_at < location_days.as_of_at
        and slots.closed_at >= {{ dbt.dateadd('day', -28, 'location_days.as_of_at') }}
    group by location_days.location_id, location_days.as_of_date
),

shift_type_window as (
    select
        location_days.location_id,
        location_days.as_of_date,
        shift_types.shift_type,
        avg(case when slots.is_understaffed then 1.0 else 0.0 end) as type_understaffed_rate_56d
    from location_days
    cross join (select distinct shift_type from slots) as shift_types
    left join slots
        on location_days.location_id = slots.location_id
        and shift_types.shift_type = slots.shift_type
        and slots.closed_at < location_days.as_of_at
        and slots.closed_at >= {{ dbt.dateadd('day', -56, 'location_days.as_of_at') }}
    group by location_days.location_id, location_days.as_of_date, shift_types.shift_type
),

latest_report as (
    select
        location_days.location_id,
        location_days.as_of_date,
        reports.headcount,
        reports.open_positions
    from location_days
    inner join reports
        on location_days.location_id = reports.location_id
        and reports.reported_at < location_days.as_of_at
    qualify row_number() over (
        partition by location_days.location_id, location_days.as_of_date
        order by reports.reported_at desc
    ) = 1
),

recent_separations as (
    select
        location_days.location_id,
        location_days.as_of_date,
        sum(reports.separations) as separations_28d
    from location_days
    inner join reports
        on location_days.location_id = reports.location_id
        and reports.reported_at < location_days.as_of_at
        and reports.reported_at >= {{ dbt.dateadd('day', -28, 'location_days.as_of_at') }}
    group by location_days.location_id, location_days.as_of_date
)

select
    shift_type_window.location_id,
    shift_type_window.shift_type,
    shift_type_window.as_of_date,
    location_window.call_out_rate_28d,
    location_window.understaffed_rate_28d,
    location_window.agency_share_28d,
    location_window.overtime_share_14d,
    shift_type_window.type_understaffed_rate_56d,
    latest_report.open_positions,
    latest_report.open_positions * 1.0
        / nullif(latest_report.headcount + latest_report.open_positions, 0) as open_position_rate,
    coalesce(recent_separations.separations_28d, 0) * 1.0
        / nullif(latest_report.headcount, 0) as turnover_rate_28d
from shift_type_window
inner join location_window
    on shift_type_window.location_id = location_window.location_id
    and shift_type_window.as_of_date = location_window.as_of_date
left join latest_report
    on shift_type_window.location_id = latest_report.location_id
    and shift_type_window.as_of_date = latest_report.as_of_date
left join recent_separations
    on shift_type_window.location_id = recent_separations.location_id
    and shift_type_window.as_of_date = recent_separations.as_of_date
