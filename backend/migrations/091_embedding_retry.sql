-- Queue for embedding calls that failed. Rows stay out of vector search until a real vector exists.

CREATE TABLE IF NOT EXISTS finance_os.embedding_retry (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    source text NOT NULL,
    source_id text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    detail text,
    attempts integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE finance_os.embedding_retry ENABLE ROW LEVEL SECURITY;
ALTER TABLE finance_os.embedding_retry FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS embedding_retry_org ON finance_os.embedding_retry;
CREATE POLICY embedding_retry_org ON finance_os.embedding_retry
    USING (org_id = app_current_org_id())
    WITH CHECK (org_id = app_current_org_id());
