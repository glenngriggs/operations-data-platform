-- A resident lives in one place at a time: each stay must end before the next one starts.

with ordered as (
    select
        *,
        lead(started_at) over (partition by resident_id order by started_at) as next_started_at
    from {{ ref('int_resident_stays') }}
)

select *
from ordered
where next_started_at is not null
    and (ended_at is null or ended_at > next_started_at)
