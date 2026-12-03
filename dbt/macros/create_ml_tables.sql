{#
    The staffing risk model writes its scores to these tables. Creating them here, empty,
    means the column contract lives with the tests on it, and a dbt build before the
    first scoring run still has tables to test. On Snowflake the ML schema comes from
    snowflake/setup.sql.
#}
{% macro create_ml_tables() %}
    {% if target.type == 'duckdb' %}
        create schema if not exists ml;
    {% endif %}
    create table if not exists ml.shift_risk (
        location_id varchar,
        shift_date date,
        shift_type varchar,
        prediction_time timestamp,
        probability double,
        is_alert boolean,
        top_reasons varchar,
        model_version varchar,
        scored_at timestamp
    );
    create table if not exists ml.location_risk_weekly (
        location_id varchar,
        week_start date,
        call_out_rate double,
        call_out_rate_z double,
        understaffed_rate double,
        understaffed_rate_z double,
        agency_share double,
        agency_share_z double,
        overtime_share double,
        overtime_share_z double,
        turnover_rate double,
        turnover_rate_z double,
        open_position_rate double,
        open_position_rate_z double,
        risk_score double,
        is_elevated boolean,
        top_signals varchar,
        model_version varchar,
        scored_at timestamp
    );
{% endmacro %}
