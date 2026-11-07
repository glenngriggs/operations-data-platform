-- Hours count only for completed shifts. A shift still in progress has scheduled hours
-- but no worked hours yet, and counting it would make coverage look worse than it is.

select
    location_id,
    shift_date as date_day,
    role_id,
    count(*) as shift_count,
    sum(case when is_completed then 1 else 0 end) as completed_shift_count,
    sum(case when is_completed then scheduled_hours else 0 end) as scheduled_hours,
    sum(case when is_completed then worked_hours else 0 end) as worked_hours
from {{ ref('int_shifts') }}
group by location_id, shift_date, role_id
