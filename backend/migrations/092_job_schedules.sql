-- Per-organisation settings for the daily automation jobs (reconciliation, digest, reports, ...).
-- No row means the job runs with the defaults: enabled, 06:00 Asia/Kolkata.

CREATE TABLE IF NOT EXISTS platform.job_schedules (
    org_id uuid NOT NULL,
    job_key text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    run_at time NOT NULL DEFAULT '06:00',
    timezone text NOT NULL DEFAULT 'Asia/Kolkata',
    last_run_at timestamptz,
    last_status text,
    last_detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_by uuid,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, job_key)
);

ALTER TABLE platform.job_schedules ENABLE ROW LEVEL SECURITY;
ALTER TABLE platform.job_schedules FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS job_schedules_org ON platform.job_schedules;
CREATE POLICY job_schedules_org ON platform.job_schedules
    USING (org_id = app_current_org_id())
    WITH CHECK (org_id = app_current_org_id());

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flora_app') THEN
        GRANT SELECT, INSERT, UPDATE ON platform.job_schedules TO flora_app;
    END IF;
END $$;
