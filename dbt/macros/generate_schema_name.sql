{#
    Use the folder's schema name as is (staging, intermediate, marts) instead of
    prefixing it with the target schema. The Snowflake roles in snowflake/setup.sql
    grant on those exact schema names.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ (custom_schema_name or target.schema) | trim }}
{%- endmacro %}
