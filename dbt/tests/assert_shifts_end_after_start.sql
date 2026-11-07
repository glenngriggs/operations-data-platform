select *
from {{ ref('int_shifts') }}
where actual_end <= actual_start
    or scheduled_end <= scheduled_start
