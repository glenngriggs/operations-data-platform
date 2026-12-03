select
    cast(holiday_date as date) as holiday_date,
    holiday_name
from {{ ref('holidays') }}
