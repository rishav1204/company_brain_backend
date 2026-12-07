"""Remember embedding failures so a retry can run. Never store a fake vector."""

from __future__ import annotations

from app.services.logger import log_event

_MEMORY: list[dict] = []


def record_failure(org_id: str, *, source: str, source_id: str, detail: str) -> None:
    row = {
        "org_id": org_id,
        "source": source,
        "source_id": source_id,
        "status": "pending",
        "detail": detail[:300],
        "attempts": 1,
    }
    _MEMORY.append(row)
    log_event("embedding.retry_queued", org_id=org_id, source=source, source_id=source_id)
    try:
        from app.services.db import get_db_conn, set_rls_org

        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO finance_os.embedding_retry (org_id, source, source_id, status, detail)
                    VALUES (%s::uuid, %s, %s, 'pending', %s)
                    """,
                    (org_id, source, source_id, detail[:300]),
                )
            conn.commit()
    except Exception:
        return


def pending(org_id: str | None = None) -> list[dict]:
    if org_id is None:
        return list(_MEMORY)
    return [row for row in _MEMORY if row.get("org_id") == org_id]
