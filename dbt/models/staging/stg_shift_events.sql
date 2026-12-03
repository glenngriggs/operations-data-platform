with source as (
    select * from {{ source('raw', 'shift_events') }}
),

deduplicated as (
    select *
    from source
    qualify row_number() over (partition by event_id order by loaded_at, kafka_offset) = 1
)

select
    event_id,
    event_type,
    schema_version,
    occurred_at,
    location_id,
    {{ json_field('payload', 'shift_id') }} as shift_id,
    {{ json_field('payload', 'staff_id') }} as staff_id,
    {{ json_field('payload', 'role_id') }} as role_id,
    cast({{ json_field('payload', 'scheduled_start') }} as timestamp) as scheduled_start,
    cast({{ json_field('payload', 'scheduled_end') }} as timestamp) as scheduled_end,
    {{ json_field('payload', 'shift_type') }} as shift_type,
    loaded_at
from deduplicated
