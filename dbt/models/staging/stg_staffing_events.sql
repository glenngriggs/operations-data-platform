with source as (
    select * from {{ source('raw', 'staffing_events') }}
),

deduplicated as (
    select *
    from source
    qualify row_number() over (partition by event_id order by loaded_at, kafka_offset) = 1
)

select
    event_id,
    event_type,
    occurred_at,
    location_id,
    cast({{ json_field('payload', 'shift_date') }} as date) as shift_date,
    {{ json_field('payload', 'shift_type') }} as shift_type,
    cast({{ json_field('payload', 'required_staff') }} as integer) as required_staff,
    cast({{ json_field('payload', 'scheduled_staff') }} as integer) as scheduled_staff,
    cast({{ json_field('payload', 'call_outs') }} as integer) as call_outs,
    cast({{ json_field('payload', 'overtime_staff') }} as integer) as overtime_staff,
    cast({{ json_field('payload', 'agency_staff') }} as integer) as agency_staff,
    cast({{ json_field('payload', 'worked_staff') }} as integer) as worked_staff,
    cast({{ json_field('payload', 'worked_hours') }} as double) as worked_hours,
    cast({{ json_field('payload', 'overtime_hours') }} as double) as overtime_hours,
    cast({{ json_field('payload', 'week_start') }} as date) as week_start,
    cast({{ json_field('payload', 'headcount') }} as integer) as headcount,
    cast({{ json_field('payload', 'open_positions') }} as integer) as open_positions,
    cast({{ json_field('payload', 'new_hires') }} as integer) as new_hires,
    cast({{ json_field('payload', 'separations') }} as integer) as separations,
    loaded_at
from deduplicated
