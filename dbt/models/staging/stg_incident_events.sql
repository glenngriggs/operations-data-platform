with source as (
    select * from {{ source('raw', 'incident_events') }}
),

deduplicated as (
    select *
    from source
    qualify row_number() over (partition by event_id order by loaded_at, kafka_offset) = 1
)

select
    event_id,
    occurred_at,
    location_id,
    {{ json_field('payload', 'incident_id') }} as incident_id,
    {{ json_field('payload', 'resident_id') }} as resident_id,
    {{ json_field('payload', 'category') }} as category,
    {{ json_field('payload', 'severity') }} as severity,
    loaded_at
from deduplicated
