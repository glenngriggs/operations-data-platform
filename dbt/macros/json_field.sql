{#
    Read one top-level field from the raw JSON payload as text. The raw tables keep the
    payload as text in both warehouses, so this is the only SQL that differs by adapter.
#}
{% macro json_field(column, field) -%}
    {{ return(adapter.dispatch('json_field')(column, field)) }}
{%- endmacro %}

{% macro duckdb__json_field(column, field) -%}
    json_extract_string({{ column }}, '$.{{ field }}')
{%- endmacro %}

{% macro snowflake__json_field(column, field) -%}
    parse_json({{ column }}):{{ field }}::varchar
{%- endmacro %}
