from __future__ import annotations

from uuid import uuid4

from psycopg.types.json import Json

from app.services.db import get_db_conn, set_rls_org


class AdjustmentRepository:
    def create(
        self,
        org_id: str,
        *,
        bank_transaction_id: str | None,
        reconciliation_id: str | None,
        adjustment_type: str,
        amount: float,
        expense_account_id: str | None,
        bank_account_id: str | None,
        metadata: dict | None = None,
    ) -> dict:
        aid = str(uuid4())
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO erp.reconciliation_adjustments (
                      id, org_id, bank_transaction_id, reconciliation_id,
                      adjustment_type, amount, expense_account_id, bank_account_id,
                      status, metadata
                    )
                    VALUES (%s::uuid,%s::uuid,%s::uuid,%s::uuid,%s,%s,%s::uuid,%s::uuid,'draft',%s::jsonb)
                    RETURNING id::text, adjustment_type, amount, status
                    """,
                    (
                        aid, org_id, bank_transaction_id, reconciliation_id,
                        adjustment_type, amount, expense_account_id, bank_account_id,
                        Json(metadata or {}),
                    ),
                )
                return dict(cur.fetchone() or {"id": aid})

    def get(self, org_id: str, *, adjustment_id: str) -> dict | None:
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id::text, bank_transaction_id::text, reconciliation_id::text,
                           adjustment_type, amount, expense_account_id::text, bank_account_id::text,
                           status, journal_id::text, metadata
                    FROM erp.reconciliation_adjustments
                    WHERE org_id = %s::uuid AND id = %s::uuid
                    """,
                    (org_id, adjustment_id),
                )
                row = cur.fetchone()
                return dict(row) if row else None

    def list(self, org_id: str, *, status: str | None = None, limit: int = 200) -> list[dict]:
        limit = max(1, min(int(limit or 200), 500))
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id::text, bank_transaction_id::text, reconciliation_id::text,
                           adjustment_type, amount, expense_account_id::text, bank_account_id::text,
                           status, journal_id::text, approved_by::text, approved_at::text,
                           metadata, created_at::text
                    FROM erp.reconciliation_adjustments
                    WHERE org_id = %s::uuid AND (%s::text IS NULL OR status = %s::text)
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (org_id, status, status, limit),
                )
                return [dict(r) for r in cur.fetchall()]

    def mark_posted(self, org_id: str, *, adjustment_id: str, journal_id: str, approved_by: str) -> dict:
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    WITH adj AS (
                      UPDATE erp.reconciliation_adjustments
                      SET status = 'posted', journal_id = %s::uuid, approved_by = %s::uuid,
                          approved_at = NOW(), updated_at = NOW()
                      WHERE org_id = %s::uuid AND id = %s::uuid
                      RETURNING id, status, journal_id, bank_transaction_id
                    ), line AS (  -- the bank line is now explained by this journal
                      UPDATE erp.bank_transactions t
                      SET reconciliation_status = 'matched', journal_id = adj.journal_id, updated_at = NOW()
                      FROM adj WHERE t.org_id = %s::uuid AND t.id = adj.bank_transaction_id
                    )
                    SELECT id::text, status, journal_id::text FROM adj
                    """,
                    (journal_id, approved_by, org_id, adjustment_id, org_id),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError("Adjustment not found")
                return dict(row)


    def mark_rejected(self, org_id: str, *, adjustment_id: str, rejected_by: str) -> dict:
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE erp.reconciliation_adjustments
                    SET status = 'rejected', approved_by = %s::uuid, approved_at = NOW(), updated_at = NOW()
                    WHERE org_id = %s::uuid AND id = %s::uuid AND status IN ('draft', 'pending_approval')
                    RETURNING id::text, status
                    """,
                    (rejected_by, org_id, adjustment_id),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError("Adjustment not found or already decided")
                return dict(row)


adjustment_repository = AdjustmentRepository()
