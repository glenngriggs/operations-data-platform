-- One row per stay: a resident at one location from an admission or transfer in until a
-- discharge or transfer out. Census then becomes a join between stays and dates.

with events as (
    select * from {{ ref('stg_resident_events') }}
),

movements as (
    select event_id, resident_id, location_id, occurred_at, 'in' as direction, 'admitted' as reason
    from events
    where event_type = 'resident_admitted'

    union all

    select event_id, resident_id, to_location_id, occurred_at, 'in', 'transferred_in'
    from events
    where event_type = 'resident_transferred'

    union all

    select event_id, resident_id, location_id, occurred_at, 'out', 'discharged'
    from events
    where event_type = 'resident_discharged'

    union all

    select event_id, resident_id, location_id, occurred_at, 'out', 'transferred_out'
    from events
    where event_type = 'resident_transferred'
),

-- A transfer leaves one location and enters another at the same instant, so at equal times
-- the move out sorts first and ends the old stay before the new one starts. The window
-- is repeated rather than named because Snowflake has no WINDOW clause.
sequenced as (
    select
        *,
        lead(direction) over (
            partition by resident_id
            order by occurred_at, case direction when 'out' then 0 else 1 end
        ) as next_direction,
        lead(occurred_at) over (
            partition by resident_id
            order by occurred_at, case direction when 'out' then 0 else 1 end
        ) as next_occurred_at,
        lead(reason) over (
            partition by resident_id
            order by occurred_at, case direction when 'out' then 0 else 1 end
        ) as next_reason
    from movements
)

select
    event_id as stay_id,
    resident_id,
    location_id,
    occurred_at as started_at,
    reason as start_reason,
    case when next_direction = 'out' then next_occurred_at end as ended_at,
    case when next_direction = 'out' then next_reason end as end_reason
from sequenced
where direction = 'in'
