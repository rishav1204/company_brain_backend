-- org.admin: organisation administration (automation schedules, company data-quality remediation,
-- connector checks). Routes already required it, but it was never in core.permissions, so nobody had it.
-- Granted to each org's admin roles; never to platform-owner style cross-tenant use (that is platform.admin).

ALTER TABLE core.permissions NO FORCE ROW LEVEL SECURITY;

INSERT INTO core.permissions (resource, action, description)
VALUES ('org', 'admin', 'Organisation administration: automation schedules, data remediation, connector checks')
ON CONFLICT (resource, action) DO NOTHING;

ALTER TABLE core.permissions FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
    org record;
BEGIN
    FOR org IN SELECT id FROM core.organizations LOOP
        PERFORM set_config('app.current_org', org.id::text, true);
        INSERT INTO core.role_permissions (role_id, permission_id)
        SELECT r.id, p.id
        FROM core.roles r
        JOIN core.permissions p ON p.permission_key = 'org.admin'
        WHERE r.org_id = org.id
          AND r.name IN ('tenant_admin', 'super_admin', 'finance_admin', 'cfo')
        ON CONFLICT DO NOTHING;
    END LOOP;
END $$;
