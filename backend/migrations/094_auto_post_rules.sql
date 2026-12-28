-- Per-organisation opt-in: let the daily close post drafted bank entries of one category without a
-- person, up to max_amount. No row (the default) means every draft waits for approval.
-- Entries are approved in the name of owner_user_id, the admin who enabled the rule.

CREATE TABLE IF NOT EXISTS erp.auto_post_rules (
    org_id uuid NOT NULL,
    category text NOT NULL,
    enabled boolean NOT NULL DEFAULT false,
    max_amount numeric(18, 2) NOT NULL CHECK (max_amount > 0),
    owner_user_id uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, category)
);

ALTER TABLE erp.auto_post_rules ENABLE ROW LEVEL SECURITY;
ALTER TABLE erp.auto_post_rules FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS auto_post_rules_org ON erp.auto_post_rules;
CREATE POLICY auto_post_rules_org ON erp.auto_post_rules
    USING (org_id = app_current_org_id())
    WITH CHECK (org_id = app_current_org_id());

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flora_app') THEN
        GRANT SELECT, INSERT, UPDATE ON erp.auto_post_rules TO flora_app;
    END IF;
END $$;
