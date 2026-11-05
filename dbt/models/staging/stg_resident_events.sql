with source as (
    select * from {{ source('raw', 'resident_events') }}
),

-- The loader already skips known event_ids, but Snowflake does not enforce keys and two
-- loaders could race, so staging keeps the first copy of each event.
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
    {{ json_field('payload', 'resident_id') }} as resident_id,
    {{ json_field('payload', 'to_location_id') }} as to_location_id,
    {{ json_field('payload', 'discharge_reason') }} as discharge_reason,
    loaded_at
from deduplicated
