-- Whole years around the data, so a Power BI date table has no gaps.
-- Weekday is counted from a known Monday because DuckDB and Snowflake name the ISO
-- weekday part differently.

with days as (
    {{ dbt.date_spine(
        'day',
        "cast('" ~ var('dim_date_start') ~ "' as date)",
        "cast('" ~ var('dim_date_end') ~ "' as date)",
    ) }}
),

numbered as (
    select
        cast(date_day as date) as date_day,
        mod({{ dbt.datediff("cast('2000-01-03' as date)", 'date_day', 'day') }}, 7) + 1
            as day_of_week
    from days
)

select
    date_day,
    extract(year from date_day) as year,
    extract(quarter from date_day) as quarter,
    extract(month from date_day) as month,
    case extract(month from date_day)
        {%- for name in ['January', 'February', 'March', 'April', 'May', 'June', 'July',
                         'August', 'September', 'October', 'November', 'December'] %}
        when {{ loop.index }} then '{{ name }}'
        {%- endfor %}
    end as month_name,
    extract(day from date_day) as day_of_month,
    day_of_week,
    case day_of_week
        {%- for name in ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday',
                         'Sunday'] %}
        when {{ loop.index }} then '{{ name }}'
        {%- endfor %}
    end as day_name,
    day_of_week in (6, 7) as is_weekend,
    holidays.holiday_date is not null as is_holiday,
    holidays.holiday_name,
    cast({{ dbt.dateadd('day', '1 - day_of_week', 'date_day') }} as date) as week_start
from numbered
left join {{ ref('stg_holidays') }} as holidays
    on numbered.date_day = holidays.holiday_date
