select
    locations.location_id,
    locations.location_name,
    locations.region_id,
    regions.region_name,
    locations.state,
    locations.capacity,
    locations.opened_on
from {{ ref('stg_locations') }} as locations
inner join {{ ref('stg_regions') }} as regions
    on locations.region_id = regions.region_id
