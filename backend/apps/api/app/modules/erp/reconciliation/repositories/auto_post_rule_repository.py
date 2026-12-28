from __future__ import annotations

from app.services.db import get_db_conn, set_rls_org

_COLS = "category, enabled, max_amount::float AS max_amount, owner_user_id::text AS owner_user_id, updated_at::text AS updated_at"


class AutoPostRuleRepository:
    def list(self, org_id: str) -> dict[str, dict]:
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            rows = conn.execute(f"SELECT {_COLS} FROM erp.auto_post_rules WHERE org_id = %s::uuid", (org_id,)).fetchall()
        return {r["category"]: dict(r) for r in rows}

    def upsert(self, org_id: str, category: str, *, enabled: bool, max_amount: float, owner_user_id: str) -> dict:
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            return dict(
                conn.execute(
                    f"""
                    INSERT INTO erp.auto_post_rules (org_id, category, enabled, max_amount, owner_user_id)
                    VALUES (%s::uuid, %s, %s, %s, %s::uuid)
                    ON CONFLICT (org_id, category) DO UPDATE
                    SET enabled = EXCLUDED.enabled, max_amount = EXCLUDED.max_amount,
                        owner_user_id = EXCLUDED.owner_user_id, updated_at = now()
                    RETURNING {_COLS}
                    """,
                    (org_id, category, enabled, max_amount, owner_user_id),
                ).fetchone()
            )


auto_post_rule_repository = AutoPostRuleRepository()
