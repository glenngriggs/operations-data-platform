-- An incident must involve a resident who was living at that location at the time.

select incidents.*
from {{ ref('fct_incidents') }} as incidents
where not exists (
    select 1
    from {{ ref('int_resident_stays') }} as stays
    where stays.resident_id = incidents.resident_id
        and stays.location_id = incidents.location_id
        and stays.started_at <= incidents.occurred_at
        and (stays.ended_at is null or stays.ended_at > incidents.occurred_at)
)
