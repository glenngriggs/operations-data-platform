select
    location_id,
    location_name,
    region_id,
    state,
    cast(capacity as integer) as capacity,
    cast(opened_on as date) as opened_on
from {{ ref('locations') }}
