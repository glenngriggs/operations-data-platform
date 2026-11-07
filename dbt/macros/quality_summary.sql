{#
    Log a short data quality summary at the end of a pipeline run:
        dbt run-operation quality_summary --args '{days: 7}'
    It runs through dbt so it works on DuckDB and Snowflake with the same credentials
    as the models. Failing rules are caught by dbt tests; this is for a person to read.
#}
{% macro quality_summary(days=7) %}
    {% if not execute %}{{ return('') }}{% endif %}

    {% set loads_sql %}
        {% for table in ['resident_events', 'shift_events', 'incident_events'] %}
        select '{{ table }}' as source_table, count(*) as row_count, max(loaded_at) as last_loaded_at
        from {{ source('raw', table) }}
        {% if not loop.last %}union all{% endif %}
        {% endfor %}
    {% endset %}
    {% for row in run_query(loads_sql).rows %}
        {% do log('raw.' ~ row[0] ~ ': ' ~ row[1] ~ ' rows, last loaded ' ~ row[2], info=true) %}
    {% endfor %}

    {% set rejected = run_query('select count(*) from ' ~ source('raw', 'rejected_events')).columns[0].values()[0] %}
    {% do log('raw.rejected_events: ' ~ rejected ~ ' messages set aside', info=true) %}

    {% set window_start = dbt.dateadd('day', 1 - days, '(select max(date_day) from ' ~ ref('fct_census_daily') ~ ')') %}
    {% set kpi_sql %}
        with census as (
            select
                sum(census) as resident_days,
                sum(capacity) as bed_days,
                sum(case when census > capacity then 1 else 0 end) as over_capacity_days
            from {{ ref('fct_census_daily') }}
            where date_day >= {{ window_start }}
        ),
        coverage as (
            select sum(worked_hours) as worked, sum(scheduled_hours) as scheduled
            from {{ ref('fct_shift_coverage') }}
            where date_day >= {{ window_start }}
        ),
        incidents as (
            select count(*) as incidents, sum(case when is_serious then 1 else 0 end) as serious
            from {{ ref('fct_incidents') }}
            where incident_date >= {{ window_start }}
        )
        select
            census.resident_days,
            round(100.0 * census.resident_days / nullif(census.bed_days, 0), 1),
            census.over_capacity_days,
            round(100.0 * coverage.worked / nullif(coverage.scheduled, 0), 1),
            incidents.incidents,
            incidents.serious,
            round(1000.0 * incidents.incidents / nullif(census.resident_days, 0), 1)
        from census cross join coverage cross join incidents
    {% endset %}
    {% set k = run_query(kpi_sql).rows[0] %}
    {% do log('Last ' ~ days ~ ' days: ' ~ k[0] ~ ' resident days, occupancy ' ~ k[1] ~ '%, '
              ~ 'staffing coverage ' ~ k[3] ~ '%, ' ~ k[4] ~ ' incidents (' ~ k[5] ~ ' serious), '
              ~ k[6] ~ ' per 1,000 resident days', info=true) %}
    {% if k[2] > 0 %}
        {% do log('WARNING: ' ~ k[2] ~ ' location-days over capacity', info=true) %}
    {% endif %}
{% endmacro %}
