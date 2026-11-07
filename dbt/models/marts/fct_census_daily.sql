-- Midnight census: a resident counts toward a day if they are at the location at the end
-- of it (00:00 UTC the next morning). Every open location gets a row for every day in
-- the data, so days with no residents show as zero instead of missing.

with stays as (
    select * from {{ ref('int_resident_stays') }}
),

resident_events as (
    select * from {{ ref('stg_resident_events') }}
),

bounds as (
    select
        min(cast(occurred_at as date)) as first_day,
        max(cast(occurred_at as date)) as last_day
    from (
        select occurred_at from resident_events
        union all
        select occurred_at from {{ ref('stg_shift_events') }}
    ) as all_events
),

location_days as (
    select
        locations.location_id,
        locations.capacity,
        dates.date_day,
        {{ dbt.dateadd('day', 1, 'dates.date_day') }} as next_midnight
    from {{ ref('dim_date') }} as dates
    cross join bounds
    cross join {{ ref('dim_location') }} as locations
    where dates.date_day between bounds.first_day and bounds.last_day
        and dates.date_day >= locations.opened_on
),

census as (
    select
        location_days.location_id,
        location_days.date_day,
        count(stays.stay_id) as census
    from location_days
    left join stays
        on stays.location_id = location_days.location_id
        and stays.started_at < location_days.next_midnight
        and (stays.ended_at is null or stays.ended_at >= location_days.next_midnight)
    group by location_days.location_id, location_days.date_day
),

movements_out as (
    select
        location_id,
        cast(occurred_at as date) as date_day,
        sum(case when event_type = 'resident_admitted' then 1 else 0 end) as admissions,
        sum(case when event_type = 'resident_discharged' then 1 else 0 end) as discharges,
        sum(case when event_type = 'resident_transferred' then 1 else 0 end) as transfers_out
    from resident_events
    group by location_id, cast(occurred_at as date)
),

movements_in as (
    select
        to_location_id as location_id,
        cast(occurred_at as date) as date_day,
        count(*) as transfers_in
    from resident_events
    where event_type = 'resident_transferred'
    group by to_location_id, cast(occurred_at as date)
)

select
    location_days.location_id,
    location_days.date_day,
    census.census,
    location_days.capacity,
    location_days.capacity - census.census as available_beds,
    coalesce(movements_out.admissions, 0) as admissions,
    coalesce(movements_out.discharges, 0) as discharges,
    coalesce(movements_in.transfers_in, 0) as transfers_in,
    coalesce(movements_out.transfers_out, 0) as transfers_out
from location_days
inner join census
    on location_days.location_id = census.location_id
    and location_days.date_day = census.date_day
left join movements_out
    on location_days.location_id = movements_out.location_id
    and location_days.date_day = movements_out.date_day
left join movements_in
    on location_days.location_id = movements_in.location_id
    and location_days.date_day = movements_in.date_day
