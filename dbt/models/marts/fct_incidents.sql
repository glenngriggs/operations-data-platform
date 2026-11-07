select
    incident_id,
    event_id,
    location_id,
    resident_id,
    occurred_at,
    cast(occurred_at as date) as incident_date,
    category,
    severity,
    case severity
        when 'low' then 1
        when 'medium' then 2
        when 'high' then 3
        when 'critical' then 4
    end as severity_rank,
    severity in ('high', 'critical') as is_serious
from {{ ref('stg_incident_events') }}
