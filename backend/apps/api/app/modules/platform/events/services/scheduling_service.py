from __future__ import annotations

from app.core.config import settings
from app.modules.platform.events.services.event_service import platform_event_service
from app.modules.platform.events.repositories.job_schedule_repository import DEFAULTS, defaults_for


class SchedulingService:
    """Emit scheduler events — workers execute heavy work."""

    def emit_scheduler_tick(self, org_id: str, *, job: str, trace_id: str | None = None) -> dict:
        return platform_event_service.publish(
            event_type="scheduler.tick",
            org_id=org_id,
            source="platform.scheduler",
            payload={"job": job},
            trace_id=trace_id,
        )

    def emit_sla_scan(self, org_id: str, *, trace_id: str | None = None) -> dict:
        return platform_event_service.publish(
            event_type="scheduler.sla.scan",
            org_id=org_id,
            source="platform.scheduler",
            payload={"job": "sla_scan"},
            trace_id=trace_id,
        )

    def emit_escalation_scan(self, org_id: str, *, trace_id: str | None = None) -> dict:
        return platform_event_service.publish(
            event_type="scheduler.escalation.scan",
            org_id=org_id,
            source="platform.scheduler",
            payload={"job": "escalation_scan"},
            trace_id=trace_id,
        )

    def emit_reconciliation_job(self, org_id: str, *, trace_id: str | None = None) -> dict:
        return platform_event_service.publish(
            event_type="scheduler.reconciliation.daily",
            org_id=org_id,
            source="platform.scheduler",
            payload={"job": "daily_reconciliation"},
            trace_id=trace_id,
        )

    def emit_compliance_job(self, org_id: str, *, trace_id: str | None = None) -> dict:
        return platform_event_service.publish(
            event_type="scheduler.compliance.daily",
            org_id=org_id,
            source="platform.scheduler",
            payload={"job": "compliance_daily"},
            trace_id=trace_id,
        )

    def emit_notification_digest(self, org_id: str, *, trace_id: str | None = None) -> dict:
        return platform_event_service.publish(
            event_type="scheduler.notifications.digest",
            org_id=org_id,
            source="platform.scheduler",
            payload={"job": "notification_digest"},
            trace_id=trace_id,
        )

    def emit_reports_daily(self, org_id: str, *, trace_id: str | None = None) -> dict:
        return platform_event_service.publish(
            event_type="scheduler.reports.daily",
            org_id=org_id,
            source="platform.scheduler",
            payload={"job": "reports_daily"},
            trace_id=trace_id,
        )

    def emit_analytics_daily(self, org_id: str, *, trace_id: str | None = None) -> dict:
        return platform_event_service.publish(
            event_type="scheduler.analytics.daily",
            org_id=org_id,
            source="platform.scheduler",
            payload={"job": "analytics_daily"},
            trace_id=trace_id,
        )

    def emit_treasury_daily(self, org_id: str, *, trace_id: str | None = None) -> dict:
        return platform_event_service.publish(
            event_type="scheduler.treasury.daily",
            org_id=org_id,
            source="platform.scheduler",
            payload={"job": "treasury_daily"},
            trace_id=trace_id,
        )

    def _daily_jobs(self):
        return (
            ("reconciliation", self.emit_reconciliation_job),
            ("compliance", self.emit_compliance_job),
            ("notification_digest", self.emit_notification_digest),
            ("reports", self.emit_reports_daily),
            ("analytics", self.emit_analytics_daily),
            ("treasury", self.emit_treasury_daily),
            # Recurring journals, accrual reversals, depreciation, dunning, retention: each is idempotent.
            ("tick", lambda org: self.emit_scheduler_tick(org, job="daily")),
        )

    def run_job_now(self, org_id: str, job_key: str) -> dict:
        """Queue one daily job immediately ("run now"); today's scheduled run still happens."""
        emit = dict(self._daily_jobs()).get(job_key)
        if emit is None:
            raise ValueError(f"Unknown job: {job_key}")
        emit(org_id)
        _record(org_id, job_key, "queued", {"trigger": "manual"})
        return {"job_key": job_key, "status": "queued"}

    def run_org_scheduled_emissions(self, org_id: str) -> dict:
        allowed = [o.strip() for o in settings.scheduler_org_ids.split(",") if o.strip()]
        if allowed and org_id not in allowed:
            return {"org_id": org_id, "emitted": [], "skipped": True, "reason": "org_not_scheduled"}
        self.emit_sla_scan(org_id)
        self.emit_escalation_scan(org_id)
        emitted = ["sla", "escalation"]
        schedules = _load_schedules(org_id)
        for name, emit in self._daily_jobs():
            cfg = {**defaults_for(name), **{k: v for k, v in schedules.get(name, {}).items() if v is not None}}
            if not cfg["enabled"]:
                continue
            local_now = _local_now(cfg["timezone"])
            if local_now.strftime("%H:%M") < cfg["run_at"]:
                continue
            key = _claim_daily(org_id, name, local_now.strftime("%Y%m%d"))
            if not key:
                continue
            try:
                emit(org_id)
            except Exception:
                _release_daily(key)  # a failed emit retries on the next tick instead of skipping the day
                raise
            _record(org_id, name, "queued")
            emitted.append(name)
        return {"org_id": org_id, "emitted": emitted}


# Daily jobs an org can configure, with labels for the settings screen.
JOBS = {
    "reconciliation": "Bank matching and draft entries for unmatched lines",
    "compliance": "Compliance checks",
    "notification_digest": "Morning finance summary and digest",
    "reports": "Refresh reports (P&L, balance sheet)",
    "analytics": "Analytics snapshots",
    "treasury": "Treasury and cash position",
    "tick": "Recurring journals, accrual reversals, depreciation, dunning",
}


def _load_schedules(org_id: str) -> dict[str, dict]:
    try:
        from app.modules.platform.events.repositories.job_schedule_repository import job_schedule_repository

        return job_schedule_repository.list(org_id)
    except Exception:  # table not migrated yet: defaults, as before
        return {}


def _record(org_id: str, job_key: str, status: str, detail: dict | None = None) -> None:
    try:
        from app.modules.platform.events.repositories.job_schedule_repository import job_schedule_repository

        job_schedule_repository.record_run(org_id, job_key, status=status, detail=detail)
    except Exception:
        pass  # bookkeeping only; never blocks the job


def _local_now(tz_name: str):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    try:
        return datetime.now(ZoneInfo(tz_name))
    except Exception:
        return datetime.now(ZoneInfo(DEFAULTS["timezone"]))


def _claim_daily(org_id: str, job: str, day: str) -> str | None:
    """The claimed key once per org, job and the org's local day, else None. Without Redis nothing is
    claimed, so daily jobs never run every minute."""
    from app.services.redis_client import get_redis_client

    client = get_redis_client()
    if client is None:
        return None
    key = f"scheduler:daily:{job}:{org_id}:{day}"
    return key if client.set(key, "1", nx=True, ex=172800) else None


def _release_daily(key: str) -> None:
    from app.services.redis_client import get_redis_client

    client = get_redis_client()
    if client is not None:
        client.delete(key)


scheduling_service = SchedulingService()
