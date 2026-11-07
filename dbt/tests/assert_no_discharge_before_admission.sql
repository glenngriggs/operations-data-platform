-- A resident can only leave (discharge or transfer out) after they were admitted.

with admissions as (
    select resident_id, min(occurred_at) as admitted_at
    from {{ ref('stg_resident_events') }}
    where event_type = 'resident_admitted'
    group by resident_id
)

select departures.*
from {{ ref('stg_resident_events') }} as departures
left join admissions on departures.resident_id = admissions.resident_id
where departures.event_type in ('resident_discharged', 'resident_transferred')
    and (admissions.admitted_at is null or departures.occurred_at < admissions.admitted_at)
