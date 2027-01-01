REVOKE ALL ON SCHEMA public FROM PUBLIC;
-- By default every role may write temporary tables and large objects, also a read-only one.
DO $$ BEGIN EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database()); END $$;
REVOKE EXECUTE ON FUNCTION lo_creat(integer), lo_create(oid), lo_from_bytea(oid, bytea) FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO aegis_app, aegis_audit, aegis_mcp;

-- Tenants, keys, spend ---------------------------------------------------------

CREATE TABLE tenants (
    name text PRIMARY KEY,
    daily_budget_usd numeric NOT NULL CHECK (daily_budget_usd >= 0)
);

CREATE TABLE api_keys (
    key_hash text PRIMARY KEY,
    tenant text NOT NULL REFERENCES tenants,
    role text NOT NULL CHECK (role IN ('app', 'approver')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE daily_spend (
    tenant text NOT NULL REFERENCES tenants,
    day date NOT NULL,
    charged_usd numeric NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant, day)
);

GRANT SELECT, INSERT, UPDATE (daily_budget_usd) ON tenants TO aegis_app;
GRANT INSERT ON api_keys TO aegis_app;
GRANT SELECT, INSERT, UPDATE (charged_usd) ON daily_spend TO aegis_app;

-- The only way to read a key: you must already know its hash.
CREATE FUNCTION resolve_api_key(p_key_hash text) RETURNS TABLE (tenant text, role text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp
AS $$ SELECT k.tenant, k.role FROM public.api_keys k WHERE k.key_hash = p_key_hash $$;

REVOKE ALL ON FUNCTION resolve_api_key FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_api_key TO aegis_app, aegis_mcp;

-- Audit log --------------------------------------------------------------------

CREATE TABLE audit_log (
    id bigint PRIMARY KEY,
    at timestamptz NOT NULL,
    tenant text,
    event text NOT NULL,
    details jsonb NOT NULL,
    prev_hash text NOT NULL,
    hash text NOT NULL
);

-- The hash covers the text that is built below. app/audit.py builds the same text when it verifies.
-- Call this last in a transaction: the lock is held until commit.
CREATE FUNCTION append_audit(p_tenant text, p_event text, p_details jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_id bigint;
    v_prev text;
    v_at timestamptz;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('audit_log'));
    SELECT a.id, a.hash INTO v_id, v_prev FROM public.audit_log a ORDER BY a.id DESC LIMIT 1;
    v_id := coalesce(v_id, 0) + 1;
    v_prev := coalesce(v_prev, repeat('0', 64));
    v_at := clock_timestamp();
    INSERT INTO public.audit_log VALUES (
        v_id, v_at, p_tenant, p_event, p_details, v_prev,
        encode(sha256(convert_to(
            jsonb_build_array(v_prev, v_id, to_char(v_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'),
                              p_tenant, p_event, p_details)::text, 'UTF8')), 'hex'));
END $$;

REVOKE ALL ON FUNCTION append_audit FROM PUBLIC;
GRANT EXECUTE ON FUNCTION append_audit TO aegis_app, aegis_audit;
GRANT SELECT ON audit_log TO aegis_app;

CREATE FUNCTION refuse_audit_change() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$;

CREATE TRIGGER audit_no_change BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION refuse_audit_change();
CREATE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_audit_change();

-- Invoices: example business data for the MCP server and the workflow ------------

CREATE TABLE invoices (
    id text PRIMARY KEY,
    tenant text NOT NULL REFERENCES tenants,
    customer text NOT NULL,
    customer_email text NOT NULL,
    currency text NOT NULL,
    total numeric(14, 2) NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'paid', 'cancelled')),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (tenant, id)
);

CREATE TABLE invoice_lines (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant text NOT NULL,
    invoice_id text NOT NULL,
    description text NOT NULL,
    quantity numeric(12, 3) NOT NULL,
    unit_price numeric(14, 2) NOT NULL,
    FOREIGN KEY (tenant, invoice_id) REFERENCES invoices (tenant, id)
);
CREATE INDEX ON invoice_lines (tenant, invoice_id);

-- Any change to an invoice or its lines bumps the version, so an old approval cannot land on new data.
CREATE FUNCTION bump_invoice_version() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN NEW.version := OLD.version + 1; RETURN NEW; END $$;
CREATE TRIGGER invoice_version BEFORE UPDATE ON invoices
    FOR EACH ROW EXECUTE FUNCTION bump_invoice_version();

CREATE FUNCTION touch_invoice() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN UPDATE public.invoices SET total = total WHERE id = OLD.invoice_id; END IF;
    IF TG_OP <> 'DELETE' THEN UPDATE public.invoices SET total = total WHERE id = NEW.invoice_id; END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER invoice_line_touch AFTER INSERT OR UPDATE OR DELETE ON invoice_lines
    FOR EACH ROW EXECUTE FUNCTION touch_invoice();

CREATE TABLE reviews (
    run_id text PRIMARY KEY,
    tenant text NOT NULL,
    invoice_id text NOT NULL,
    status text NOT NULL,
    invoice_version integer,
    old_total numeric(14, 2),
    new_total numeric(14, 2),
    explanation text,
    decided_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant, invoice_id) REFERENCES invoices (tenant, id)
);

GRANT SELECT, UPDATE (total) ON invoices TO aegis_app;
GRANT SELECT ON invoice_lines TO aegis_app;
GRANT SELECT, INSERT, UPDATE ON reviews TO aegis_app;

-- MCP role: chosen columns only (no customer_email), and only rows of the tenant whose key it holds.
GRANT SELECT (id, customer, currency, total, status) ON invoices TO aegis_mcp;
GRANT SELECT (id, invoice_id, description, quantity, unit_price) ON invoice_lines TO aegis_mcp;

ALTER TABLE invoices ENABLE ROW LEVEL SECURITY;
ALTER TABLE invoice_lines ENABLE ROW LEVEL SECURITY;
CREATE POLICY app_all ON invoices TO aegis_app USING (true);
CREATE POLICY app_all ON invoice_lines TO aegis_app USING (true);
CREATE POLICY mcp_own_tenant ON invoices FOR SELECT TO aegis_mcp USING (tenant = (
    SELECT k.tenant FROM resolve_api_key(current_setting('app.key_hash', true)) k WHERE k.role = 'app'));
CREATE POLICY mcp_own_tenant ON invoice_lines FOR SELECT TO aegis_mcp USING (tenant = (
    SELECT k.tenant FROM resolve_api_key(current_setting('app.key_hash', true)) k WHERE k.role = 'app'));
