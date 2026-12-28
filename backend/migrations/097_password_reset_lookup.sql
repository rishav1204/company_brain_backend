-- Password reset runs as flora_app before anyone signs in. core.users and core.password_reset_tokens are
-- FORCE ROW LEVEL SECURITY, so the email lookup found nobody and "forgot password" never sent an email.
-- Like core.lookup_users_for_login (090), these are owned by the migration role and do one narrow thing each.

-- Store a reset token for the active user with this email. Returns that user, or nothing.
-- shortcut: an email that is active in two orgs resets the one signed into most recently.
CREATE OR REPLACE FUNCTION core.issue_password_reset(p_email text, p_token_hash text, p_expires_at timestamptz)
RETURNS TABLE (user_id uuid, org_id uuid, email text)
LANGUAGE sql
VOLATILE
SECURITY DEFINER
SET search_path = core, public
AS $$
    WITH u AS (
        SELECT id, org_id, email::text AS email FROM core.users
        WHERE lower(email) = lower(p_email) AND status = 'active'
        ORDER BY last_login_at DESC NULLS LAST, created_at DESC
        LIMIT 1
    ), t AS (
        INSERT INTO core.password_reset_tokens (user_id, token_hash, expires_at)
        SELECT id, p_token_hash, p_expires_at FROM u
    )
    SELECT id, org_id, email FROM u;
$$;

-- Use a reset token once. Returns its user and org, or nothing when it is unknown, used or expired.
CREATE OR REPLACE FUNCTION core.consume_password_reset(p_token_hash text)
RETURNS TABLE (user_id uuid, org_id uuid)
LANGUAGE sql
VOLATILE
SECURITY DEFINER
SET search_path = core, public
AS $$
    WITH t AS (
        UPDATE core.password_reset_tokens SET used_at = now()
        WHERE token_hash = p_token_hash AND used_at IS NULL AND expires_at > now()
        RETURNING user_id
    )
    SELECT u.id, u.org_id FROM t JOIN core.users u ON u.id = t.user_id;
$$;

REVOKE ALL ON FUNCTION core.issue_password_reset(text, text, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.consume_password_reset(text) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flora_app') THEN
        GRANT EXECUTE ON FUNCTION core.issue_password_reset(text, text, timestamptz) TO flora_app;
        GRANT EXECUTE ON FUNCTION core.consume_password_reset(text) TO flora_app;
    END IF;
END $$;
