"""platform.job_schedules: per-org on/off, local run time and last run of each daily job."""
from __future__ import annotations

from psycopg.types.json import Json

from app.services.db import get_db_conn, set_rls_org

DEFAULTS = {"enabled": True, "run_at": "06:00", "timezone": "Asia/Kolkata"}
# Staggered so each job sees the one before it: journals, then bank lines, then reports, then the summary.
DEFAULT_RUN_AT = {
    "tick": "05:00",
    "reconciliation": "05:30",
    "treasury": "06:00",
    "reports": "06:15",
    "compliance": "06:15",
    "analytics": "06:30",
    "notification_digest": "07:00",
}


def defaults_for(job_key: str) -> dict:
    return {**DEFAULTS, "run_at": DEFAULT_RUN_AT.get(job_key, DEFAULTS["run_at"])}


class JobScheduleRepository:
    def list(self, org_id: str) -> dict[str, dict]:
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            rows = conn.execute(
                """
                SELECT job_key, enabled, to_char(run_at, 'HH24:MI') AS run_at, timezone,
                       last_run_at::text AS last_run_at, last_status, last_detail, updated_at::text AS updated_at
                FROM platform.job_schedules WHERE org_id = %s::uuid
                """,
                (org_id,),
            ).fetchall()
        return {r["job_key"]: dict(r) for r in rows}

    def upsert(self, org_id: str, job_key: str, *, enabled: bool, run_at: str, timezone: str, updated_by: str | None) -> dict:
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            return dict(
                conn.execute(
                    """
                    INSERT INTO platform.job_schedules (org_id, job_key, enabled, run_at, timezone, updated_by)
                    VALUES (%s::uuid, %s, %s, %s::time, %s, %s::uuid)
                    ON CONFLICT (org_id, job_key) DO UPDATE
                    SET enabled = EXCLUDED.enabled, run_at = EXCLUDED.run_at, timezone = EXCLUDED.timezone,
                        updated_by = EXCLUDED.updated_by, updated_at = now()
                    RETURNING job_key, enabled, to_char(run_at, 'HH24:MI') AS run_at, timezone
                    """,
                    (org_id, job_key, enabled, run_at, timezone, updated_by),
                ).fetchone()
            )

    def record_run(self, org_id: str, job_key: str, *, status: str, detail: dict | None = None) -> None:
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            conn.execute(
                """
                INSERT INTO platform.job_schedules (org_id, job_key, last_run_at, last_status, last_detail)
                VALUES (%s::uuid, %s, now(), %s, %s)
                ON CONFLICT (org_id, job_key) DO UPDATE
                SET last_run_at = now(), last_status = EXCLUDED.last_status, last_detail = EXCLUDED.last_detail
                """,
                (org_id, job_key, status, Json(detail or {})),
            )


job_schedule_repository = JobScheduleRepository()
