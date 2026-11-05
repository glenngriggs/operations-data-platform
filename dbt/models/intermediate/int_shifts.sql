-- One row per shift, joining its start and end events. A shift that has started but not
-- ended yet has no actual end and no worked hours.

with events as (
    select * from {{ ref('stg_shift_events') }}
),

started as (
    select * from events where event_type = 'shift_started'
),

ended as (
    select * from events where event_type = 'shift_ended'
)

select
    started.shift_id,
    started.location_id,
    started.staff_id,
    started.role_id,
    cast(started.scheduled_start as date) as shift_date,
    started.scheduled_start,
    started.scheduled_end,
    started.occurred_at as actual_start,
    ended.occurred_at as actual_end,
    ended.shift_id is not null as is_completed,
    {{ dbt.datediff('started.scheduled_start', 'started.scheduled_end', 'minute') }} / 60.0
        as scheduled_hours,
    case
        when ended.shift_id is not null
            then {{ dbt.datediff('started.occurred_at', 'ended.occurred_at', 'minute') }} / 60.0
    end as worked_hours
from started
left join ended on started.shift_id = ended.shift_id
