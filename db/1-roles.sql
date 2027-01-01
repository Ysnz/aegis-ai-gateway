-- Cluster-wide roles, run once by psql when the database volume is created.
\getenv app_password AEGIS_APP_PASSWORD
\getenv audit_password AEGIS_AUDIT_PASSWORD
\getenv mcp_password AEGIS_MCP_PASSWORD

CREATE ROLE aegis_app LOGIN PASSWORD :'app_password';
CREATE ROLE aegis_audit LOGIN PASSWORD :'audit_password';
CREATE ROLE aegis_mcp LOGIN PASSWORD :'mcp_password';

-- Defaults only: a session can change them. The missing write grants in 2-schema.sql are the real barrier.
ALTER ROLE aegis_mcp SET default_transaction_read_only = on;
ALTER ROLE aegis_mcp SET statement_timeout = '2s';
