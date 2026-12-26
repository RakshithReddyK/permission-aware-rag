-- Phase 1 schema, database roles and row-level security (ADR 001, ADR 002).
-- Run once, as the migration role (superuser), on an empty database.
-- app and ingest get no password here; set it where the database is deployed.
\set ON_ERROR_STOP on
BEGIN;

CREATE EXTENSION vector;

CREATE ROLE app LOGIN NOSUPERUSER NOBYPASSRLS;
CREATE ROLE ingest LOGIN NOSUPERUSER NOBYPASSRLS;
CREATE ROLE auth_reader NOLOGIN NOSUPERUSER NOBYPASSRLS;  -- owns authenticate() only

-- Every key and foreign key carries tenant_id: constraint checks bypass RLS.
CREATE TABLE tenants (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL UNIQUE
);

CREATE TABLE users (
    tenant_id uuid NOT NULL REFERENCES tenants,
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    name text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, name)
);

CREATE TABLE roles (
    tenant_id uuid NOT NULL REFERENCES tenants,
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    name text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, name)
);

CREATE TABLE user_roles (
    tenant_id uuid NOT NULL,
    user_id uuid NOT NULL,
    role_id uuid NOT NULL,
    PRIMARY KEY (tenant_id, user_id, role_id),
    FOREIGN KEY (tenant_id, user_id) REFERENCES users ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, role_id) REFERENCES roles ON DELETE CASCADE
);

-- token_hash is unique across tenants on purpose: login happens before the tenant is known.
CREATE TABLE api_tokens (
    token_hash text PRIMARY KEY,  -- sha256 hex of a random token
    tenant_id uuid NOT NULL,
    user_id uuid NOT NULL,
    FOREIGN KEY (tenant_id, user_id) REFERENCES users ON DELETE CASCADE
);

CREATE TABLE documents (
    tenant_id uuid NOT NULL REFERENCES tenants,
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    source_id text NOT NULL,
    version integer NOT NULL DEFAULT 1,
    title text NOT NULL,
    source_url text,
    effective_on date,
    version_ended_on date,  -- this version ended; a newer one may exist
    source_downloaded_on date,  -- when the export it was loaded from was downloaded
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, source_id)
);

CREATE TABLE document_roles (
    tenant_id uuid NOT NULL,
    document_id uuid NOT NULL,
    role_id uuid NOT NULL,
    PRIMARY KEY (tenant_id, document_id, role_id),
    FOREIGN KEY (tenant_id, document_id) REFERENCES documents ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, role_id) REFERENCES roles ON DELETE CASCADE
);

-- The keys below lead with tenant_id, so they are ADR 002's B-tree on tenant_id.
CREATE TABLE chunks (
    tenant_id uuid NOT NULL,
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    document_id uuid NOT NULL,
    ordinal integer NOT NULL,
    text text NOT NULL,
    embedding vector(1024) NOT NULL,
    embed_model text NOT NULL,
    embed_dim integer NOT NULL CHECK (embed_dim = 1024),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, document_id, ordinal),
    FOREIGN KEY (tenant_id, document_id) REFERENCES documents ON DELETE CASCADE
);

-- Request context. Raises when unset OR empty: a pooled connection keeps an empty
-- string after a transaction-local setting ends, which must not read as "no rows".
CREATE FUNCTION ctx(name text) RETURNS uuid
LANGUAGE plpgsql STABLE AS $$
DECLARE
    value text := current_setting(name, true);
BEGIN
    IF value IS NULL OR value = '' THEN
        RAISE EXCEPTION 'missing request context: %', name;
    END IF;
    RETURN value::uuid;
END
$$;

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['tenants', 'users', 'roles', 'user_roles', 'api_tokens',
                             'documents', 'document_roles', 'chunks']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    END LOOP;
END
$$;

-- app: read only, tenant and then user. (SELECT ctx(...)) is evaluated once per query.
GRANT SELECT ON tenants, users, roles, user_roles, documents, document_roles, chunks TO app;

CREATE POLICY app_read ON tenants FOR SELECT TO app
    USING (id = (SELECT ctx('app.tenant_id')));
CREATE POLICY app_read ON users FOR SELECT TO app
    USING (tenant_id = (SELECT ctx('app.tenant_id')) AND id = (SELECT ctx('app.user_id')));
CREATE POLICY app_read ON roles FOR SELECT TO app
    USING (tenant_id = (SELECT ctx('app.tenant_id')));
CREATE POLICY app_read ON user_roles FOR SELECT TO app
    USING (tenant_id = (SELECT ctx('app.tenant_id')) AND user_id = (SELECT ctx('app.user_id')));
CREATE POLICY app_read ON document_roles FOR SELECT TO app
    USING (tenant_id = (SELECT ctx('app.tenant_id')));

-- The user join is spelled out in both policies, so neither relies on another table's policy.
CREATE POLICY app_read ON documents FOR SELECT TO app
    USING (
        tenant_id = (SELECT ctx('app.tenant_id'))
        AND EXISTS (
            SELECT 1
            FROM document_roles dr
            JOIN user_roles ur ON ur.tenant_id = dr.tenant_id AND ur.role_id = dr.role_id
            WHERE dr.tenant_id = documents.tenant_id
              AND dr.document_id = documents.id
              AND ur.user_id = (SELECT ctx('app.user_id'))
        )
    );
CREATE POLICY app_read ON chunks FOR SELECT TO app
    USING (
        tenant_id = (SELECT ctx('app.tenant_id'))
        AND EXISTS (
            SELECT 1
            FROM document_roles dr
            JOIN user_roles ur ON ur.tenant_id = dr.tenant_id AND ur.role_id = dr.role_id
            WHERE dr.tenant_id = chunks.tenant_id
              AND dr.document_id = chunks.document_id
              AND ur.user_id = (SELECT ctx('app.user_id'))
        )
    );

-- ingest: writes documents for one tenant at a time. No user context.
GRANT SELECT ON tenants, roles TO ingest;
GRANT SELECT, INSERT, UPDATE, DELETE ON documents, document_roles, chunks TO ingest;

CREATE POLICY ingest_read ON tenants FOR SELECT TO ingest
    USING (id = (SELECT ctx('app.tenant_id')));
CREATE POLICY ingest_read ON roles FOR SELECT TO ingest
    USING (tenant_id = (SELECT ctx('app.tenant_id')));
CREATE POLICY ingest_all ON documents TO ingest
    USING (tenant_id = (SELECT ctx('app.tenant_id')))
    WITH CHECK (tenant_id = (SELECT ctx('app.tenant_id')));
CREATE POLICY ingest_all ON document_roles TO ingest
    USING (tenant_id = (SELECT ctx('app.tenant_id')))
    WITH CHECK (tenant_id = (SELECT ctx('app.tenant_id')));
CREATE POLICY ingest_all ON chunks TO ingest
    USING (tenant_id = (SELECT ctx('app.tenant_id')))
    WITH CHECK (tenant_id = (SELECT ctx('app.tenant_id')));

-- Login: app may call this, but cannot read api_tokens.
GRANT SELECT ON api_tokens TO auth_reader;
CREATE POLICY auth_lookup ON api_tokens FOR SELECT TO auth_reader USING (true);

CREATE FUNCTION authenticate(p_token_hash text)
RETURNS TABLE (tenant_id uuid, user_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT t.tenant_id, t.user_id FROM public.api_tokens t WHERE t.token_hash = p_token_hash
$$;
ALTER FUNCTION authenticate(text) OWNER TO auth_reader;
REVOKE ALL ON FUNCTION authenticate(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION authenticate(text) TO app;

COMMIT;
