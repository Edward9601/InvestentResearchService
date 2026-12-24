-- depends: 20261223_01_sec_facts_schema
-- migrate:up

SET ROLE sec_facts_owner;

-- A schema-local revoke cannot override PostgreSQL's global PUBLIC EXECUTE default.
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

RESET ROLE;
