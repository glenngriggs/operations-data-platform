-- One row per slot with the features the understaffing model may use. The prediction
-- time is when the slot was published (7 days ahead), and everything here was known
-- by then: the calendar, the slot as scheduled, and history up to that midnight.

with slots as (
    select * from {{ ref('fct_shift_staffing') }}
)

select
    slots.location_id,
    slots.shift_date,
    slots.shift_type,
    slots.published_at as prediction_time,
    locations.region_id,
    locations.capacity,
    dates.day_of_week,
    dates.is_weekend,
    dates.is_holiday,
    dates.month,
    dates.month in (12, 1, 2) as is_winter,
    slots.required_staff,
    slots.scheduled_staff,
    slots.schedule_gap,
    history.call_out_rate_28d,
    history.understaffed_rate_28d,
    history.agency_share_28d,
    history.overtime_share_14d,
    history.type_understaffed_rate_56d,
    history.open_positions,
    history.open_position_rate,
    history.turnover_rate_28d,
    slots.is_closed,
    slots.is_understaffed
from slots
inner join {{ ref('dim_location') }} as locations
    on slots.location_id = locations.location_id
inner join {{ ref('dim_date') }} as dates
    on slots.shift_date = dates.date_day
left join {{ ref('feat_location_history') }} as history
    on slots.location_id = history.location_id
    and slots.shift_type = history.shift_type
    and cast(slots.published_at as date) = history.as_of_date
