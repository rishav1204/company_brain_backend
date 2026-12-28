-- Accepting an invite runs as flora_app before any org is selected. core.user_invites is under row level
-- security, so looking the invite up by token found nothing and every invite answered "Invalid or expired".
-- Like core.lookup_users_for_login (090), this function is owned by the migration role and returns at most
-- one pending invite for one token hash; the app then sets app.current_org for everything else.

CREATE OR REPLACE FUNCTION core.lookup_pending_invite(p_token_hash text)
RETURNS TABLE (
    id uuid,
    org_id uuid,
    email text,
    role_id uuid,
    company_id uuid,
    branch_id uuid,
    expires_at timestamptz,
    status text
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = core, public
AS $$
    SELECT i.id, i.org_id, i.email::text, i.role_id, i.company_id, i.branch_id, i.expires_at, i.status::text
    FROM core.user_invites i
    WHERE i.token_hash = p_token_hash AND i.status = 'pending'
    LIMIT 1;
$$;

REVOKE ALL ON FUNCTION core.lookup_pending_invite(text) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flora_app') THEN
        GRANT EXECUTE ON FUNCTION core.lookup_pending_invite(text) TO flora_app;
    END IF;
END $$;
