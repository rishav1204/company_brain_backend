-- Login runs as flora_app before any org is selected. core.users is FORCE ROW
-- LEVEL SECURITY, so that lookup returns zero rows and POST /auth/login answers
-- 401 even when the email and password are correct. This function is owned by
-- the migration role (which bypasses RLS) and returns at most two matches for
-- one email. The app then sets app.current_org for roles and permissions.

CREATE OR REPLACE FUNCTION core.lookup_users_for_login(
    p_email text,
    p_org_id uuid DEFAULT NULL,
    p_org_slug text DEFAULT NULL
)
RETURNS TABLE (
    id uuid,
    org_id uuid,
    email text,
    display_name text,
    status text,
    password_hash text,
    mfa_enabled boolean,
    phone text,
    last_login_at timestamptz,
    idp_subject text,
    idp_provider text,
    created_at timestamptz
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = core, public
AS $$
    SELECT
        u.id,
        u.org_id,
        u.email::text,
        u.display_name::text,
        u.status::text,
        u.password_hash,
        u.mfa_enabled,
        u.phone::text,
        u.last_login_at,
        u.idp_subject,
        u.idp_provider,
        u.created_at
    FROM core.users u
    LEFT JOIN core.organizations o ON o.id = u.org_id
    WHERE lower(u.email) = lower(p_email)
      AND (p_org_id IS NULL OR u.org_id = p_org_id)
      AND (p_org_slug IS NULL OR lower(o.slug) = lower(p_org_slug))
    ORDER BY u.created_at ASC
    LIMIT 2;
$$;

REVOKE ALL ON FUNCTION core.lookup_users_for_login(text, uuid, text) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flora_app') THEN
        GRANT EXECUTE ON FUNCTION core.lookup_users_for_login(text, uuid, text) TO flora_app;
    END IF;
END $$;
