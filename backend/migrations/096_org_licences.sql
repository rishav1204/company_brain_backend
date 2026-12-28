-- Licences: how long an organisation may use the product and with how many users.
-- valid_until NULL = no expiry (the platform's own org, and existing tenants until the operator sets one).
-- After valid_until the org keeps full use for grace_days, then becomes read-only until renewed.
-- max_users NULL = the plan's max_users.

ALTER TABLE billing.org_subscriptions
    ADD COLUMN IF NOT EXISTS valid_until timestamptz NULL,
    ADD COLUMN IF NOT EXISTS grace_days integer NOT NULL DEFAULT 15,
    ADD COLUMN IF NOT EXISTS max_users integer NULL;

-- The platform operator's tenant list. Runs as flora_app with no org selected, and every table here is
-- under row level security, so like core.lookup_pending_invite (095) it is owned by the migration role.
-- It returns names and licence fields only, no finance data; the API allows it to platform.admin only.
CREATE OR REPLACE FUNCTION billing.platform_tenant_licences()
RETURNS TABLE (
    org_id uuid,
    name text,
    slug text,
    created_at timestamptz,
    plan_key text,
    valid_until timestamptz,
    grace_days integer,
    max_users integer,
    plan_max_users integer,
    users integer,
    pending_invites integer,
    pending_invite_id uuid,
    pending_invite_email text
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = billing, core, public
AS $$
    SELECT o.id, o.name::text, o.slug::text, o.created_at,
           s.plan_key::text, s.valid_until, COALESCE(s.grace_days, 15), s.max_users,
           (SELECT l.limit_value FROM billing.plan_limits l WHERE l.plan_key = s.plan_key AND l.limit_code = 'max_users'),
           (SELECT COUNT(*)::int FROM core.users u WHERE u.org_id = o.id AND u.status <> 'disabled'),
           (SELECT COUNT(*)::int FROM core.user_invites i WHERE i.org_id = o.id AND i.status = 'pending' AND i.expires_at > now()),
           p.id, p.email::text
    FROM core.organizations o
    LEFT JOIN billing.org_subscriptions s ON s.org_id = o.id
    LEFT JOIN LATERAL (
        SELECT i.id, i.email FROM core.user_invites i
        WHERE i.org_id = o.id AND i.status = 'pending'
        ORDER BY i.created_at DESC LIMIT 1
    ) p ON true
    ORDER BY o.created_at DESC;
$$;

REVOKE ALL ON FUNCTION billing.platform_tenant_licences() FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flora_app') THEN
        GRANT EXECUTE ON FUNCTION billing.platform_tenant_licences() TO flora_app;
    END IF;
END $$;
