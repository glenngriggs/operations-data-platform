-- One-time Snowflake setup for the Operations Data Platform.
-- Run as an administrator who can use SYSADMIN and SECURITYADMIN. Safe to run again.
--
-- Roles:
--   OPS_LOADER       creates and writes the tables in RAW, nothing else
--   OPS_TRANSFORMER  reads RAW, builds STAGING, INTERMEDIATE and MARTS (dbt)
--   OPS_REPORTER     reads MARTS (Power BI)
--
-- Before running, replace the two <public key> placeholders with the service users'
-- RSA public keys (the body of the .pub file without the BEGIN and END lines).

use role sysadmin;

create warehouse if not exists ops_wh
    warehouse_size = xsmall
    auto_suspend = 60
    auto_resume = true
    initially_suspended = true;

create database if not exists ops;
create schema if not exists ops.raw;
create schema if not exists ops.staging;
create schema if not exists ops.intermediate;
create schema if not exists ops.marts;
create schema if not exists ops.features;
create schema if not exists ops.ml;


use role securityadmin;

create role if not exists ops_loader;
create role if not exists ops_transformer;
create role if not exists ops_reporter;

-- Custom roles roll up to SYSADMIN so administrators can see and manage what they own.
grant role ops_loader to role sysadmin;
grant role ops_transformer to role sysadmin;
grant role ops_reporter to role sysadmin;

grant usage on warehouse ops_wh to role ops_loader;
grant usage on warehouse ops_wh to role ops_transformer;
grant usage on warehouse ops_wh to role ops_reporter;

grant usage on database ops to role ops_loader;
grant usage on database ops to role ops_transformer;
grant usage on database ops to role ops_reporter;

-- Loader: creates the raw tables on first run, so it owns them and can insert. CREATE
-- TABLE also covers the temporary table it stages each batch in.
grant usage, create table on schema ops.raw to role ops_loader;

-- Transformer: read-only on RAW, including tables the loader creates later.
grant usage on schema ops.raw to role ops_transformer;
grant select on all tables in schema ops.raw to role ops_transformer;
grant select on future tables in schema ops.raw to role ops_transformer;

grant usage, create table, create view on schema ops.staging to role ops_transformer;
grant usage, create table, create view on schema ops.intermediate to role ops_transformer;
grant usage, create table, create view on schema ops.marts to role ops_transformer;
grant usage, create table, create view on schema ops.features to role ops_transformer;
-- The staffing risk model also runs as the transformer: dbt creates the ML tables and
-- the model writes scores into them, staging files through a temporary stage.
grant usage, create table, create stage, create file format on schema ops.ml
    to role ops_transformer;

-- Reporter: marts and scores, nothing else. dbt replaces tables on every build, and
-- future grants apply to each new table, so access survives rebuilds.
grant usage on schema ops.marts to role ops_reporter;
grant select on all tables in schema ops.marts to role ops_reporter;
grant select on all views in schema ops.marts to role ops_reporter;
grant select on future tables in schema ops.marts to role ops_reporter;
grant select on future views in schema ops.marts to role ops_reporter;
-- And the risk scores, for reports that show them next to the marts.
grant usage on schema ops.ml to role ops_reporter;
grant select on all tables in schema ops.ml to role ops_reporter;
grant select on future tables in schema ops.ml to role ops_reporter;


-- Service users sign in with key pairs. TYPE = SERVICE blocks password login entirely.
use role useradmin;

create user if not exists ops_loader_svc
    type = service
    default_role = ops_loader
    default_warehouse = ops_wh
    rsa_public_key = '<loader public key>';

create user if not exists ops_transformer_svc
    type = service
    default_role = ops_transformer
    default_warehouse = ops_wh
    rsa_public_key = '<transformer public key>';

use role securityadmin;

grant role ops_loader to user ops_loader_svc;
grant role ops_transformer to user ops_transformer_svc;

-- Grant OPS_REPORTER to the people or the Power BI service account that read reports:
-- grant role ops_reporter to user <report user>;
