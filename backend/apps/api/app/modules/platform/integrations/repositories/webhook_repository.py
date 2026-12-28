from __future__ import annotations

from app.services.repository_pagination import clamp_limit

from uuid import uuid4

from psycopg.types.json import Json

from app.services.db import get_db_conn, set_rls_org


class WebhookRepository:
    def schema_ready(self) -> bool:
        from app.services.schema_registry import table_ready

        return table_ready("integrations", "webhook_subscriptions")

    def create_subscription(
        self,
        org_id: str,
        *,
        endpoint_url: str,
        secret_hash: str,
        secret_encrypted: str | None,
        event_types: list[str],
    ) -> dict:
        from app.services.request_memo import forget

        forget(f"webhook_subs:{org_id}:500")
        sub_id = str(uuid4())
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO integrations.webhook_subscriptions (
                      id, org_id, endpoint_url, secret_hash, secret_encrypted, event_types
                    )
                    VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s::jsonb)
                    RETURNING id::text, endpoint_url, event_types, is_active, created_at::text
                    """,
                    (sub_id, org_id, endpoint_url, secret_hash, secret_encrypted, Json(event_types or [])),
                )
                return dict(cur.fetchone() or {"id": sub_id})

    def list_subscriptions(self, org_id: str, limit: int = 500) -> list[dict]:
        limit = clamp_limit(limit)
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id::text, endpoint_url, event_types, is_active, created_at::text
                    FROM integrations.webhook_subscriptions
                    WHERE org_id = %s::uuid
                    ORDER BY created_at DESC
                    LIMIT %s

                    """,
                    (org_id, limit),
                )
                return [dict(r) for r in (cur.fetchall() or [])]

    def list_subscriptions_with_secrets(self, org_id: str, limit: int = 500) -> list[dict]:
        from app.services.request_memo import remember

        return remember(f"webhook_subs:{org_id}:{limit}", lambda: self._list_subscriptions_with_secrets(org_id, limit))

    def _list_subscriptions_with_secrets(self, org_id: str, limit: int) -> list[dict]:
        limit = clamp_limit(limit)
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id::text, endpoint_url, secret_encrypted, event_types, is_active
                    FROM integrations.webhook_subscriptions
                    WHERE org_id = %s::uuid AND is_active = TRUE
                    LIMIT %s

                    """,
                    (org_id, limit),
                )
                return [dict(r) for r in (cur.fetchall() or [])]

    def update_name(self, org_id: str, *, subscription_id: str, name: str) -> None:
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE integrations.webhook_subscriptions
                    SET name = %s
                    WHERE org_id = %s::uuid AND id = %s::uuid
                    """,
                    (name, org_id, subscription_id),
                )
                conn.commit()

    def deactivate(self, org_id: str, *, subscription_id: str) -> dict:
        from app.services.request_memo import forget

        forget(f"webhook_subs:{org_id}:500")
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE integrations.webhook_subscriptions
                    SET is_active = FALSE
                    WHERE org_id = %s::uuid AND id = %s::uuid
                    RETURNING id::text, is_active
                    """,
                    (org_id, subscription_id),
                )
                row = cur.fetchone()
                return dict(row) if row else {"id": subscription_id, "status": "not_found"}


webhook_repository = WebhookRepository()

