-- Least-privilege application role krok_app (fix wave 2, third independent audit).
--
-- The engine's API, scanner and CLI connect as krok_app: data access on the schema only
-- (SELECT/INSERT/UPDATE/DELETE on tables, sequences), no DDL, no CREATE DATABASE or ROLE.
-- Migrations keep running as the owner role (POSTGRES_USER), and every table the owner
-- creates later is granted to krok_app by the default privileges below. audit_events is
-- append-only for the application: it may insert and read, never rewrite history.
--
-- Idempotent; run by the postgres image on first initialization
-- (deploy/postgres/initdb/10-krok-app-role.sh) and by deploy/upgrade-db-role.sh on every
-- deploy, as the owner, with psql variables app_password, owner_role and database_name.

SELECT 'CREATE ROLE krok_app'
WHERE NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'krok_app')
\gexec

ALTER ROLE krok_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    PASSWORD :'app_password';

GRANT CONNECT ON DATABASE :"database_name" TO krok_app;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO krok_app;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO krok_app;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO krok_app;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO krok_app;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO krok_app;

-- Before the first migration these tables do not exist yet; the next run revokes.
SELECT 'REVOKE UPDATE, DELETE ON public.audit_events FROM krok_app'
WHERE to_regclass('public.audit_events') IS NOT NULL
\gexec
SELECT 'REVOKE INSERT, UPDATE, DELETE ON public.alembic_version FROM krok_app'
WHERE to_regclass('public.alembic_version') IS NOT NULL
\gexec
