-- One row per direct care slot. A slot appears once it is published and gains its
-- outcome when it closes, so upcoming slots are here too, with is_closed false.

with events as (
    select * from {{ ref('stg_staffing_events') }}
),

published as (
    select * from events where event_type = 'shift_scheduled'
),

closed as (
    select * from events where event_type = 'shift_staffing_closed'
)

select
    published.location_id,
    published.shift_date,
    published.shift_type,
    published.occurred_at as published_at,
    published.required_staff,
    published.scheduled_staff,
    published.required_staff - published.scheduled_staff as schedule_gap,
    closed.occurred_at as closed_at,
    closed.event_id is not null as is_closed,
    closed.call_outs,
    closed.overtime_staff,
    closed.agency_staff,
    closed.worked_staff,
    closed.worked_hours,
    closed.overtime_hours,
    case
        when closed.event_id is not null
            then closed.worked_staff < published.required_staff
    end as is_understaffed
from published
left join closed
    on published.location_id = closed.location_id
    and published.shift_date = closed.shift_date
    and published.shift_type = closed.shift_type
