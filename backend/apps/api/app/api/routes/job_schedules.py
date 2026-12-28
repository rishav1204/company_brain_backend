"""Daily automation settings: which jobs run, when (org local time), and how the last run went."""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator

from app.modules.core.iam.middleware.permission_guard import require_permission
from app.modules.platform.events.repositories.job_schedule_repository import DEFAULTS, defaults_for, job_schedule_repository
from app.modules.platform.events.services.scheduling_service import JOBS, scheduling_service

router = APIRouter(prefix="/platform/schedules", tags=["platform-schedules"])
_READ = require_permission("organization.read")
_MANAGE = require_permission("org.admin")


class ScheduleUpdate(BaseModel):
    enabled: bool = True
    run_at: str | None = None  # None: the job's default time
    timezone: str = DEFAULTS["timezone"]

    @field_validator("run_at")
    @classmethod
    def _hh_mm(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
            raise ValueError("run_at must be HH:MM (24h)")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        from zoneinfo import ZoneInfo

        try:
            ZoneInfo(v)
        except Exception as exc:
            raise ValueError("unknown timezone") from exc
        return v


def _known(job_key: str) -> None:
    if job_key not in JOBS:
        raise HTTPException(status_code=404, detail=f"Unknown job: {job_key}")


@router.get("")
def list_schedules(context=Depends(_READ)) -> dict:
    saved = job_schedule_repository.list(context.org_id)
    items = []
    for key, label in JOBS.items():
        row = saved.get(key, {})
        default = defaults_for(key)
        items.append({
            "job_key": key,
            "label": label,
            "enabled": row.get("enabled", DEFAULTS["enabled"]),
            "run_at": row.get("run_at") or default["run_at"],
            "default_run_at": default["run_at"],
            "timezone": row.get("timezone") or DEFAULTS["timezone"],
            "last_run_at": row.get("last_run_at"),
            "last_status": row.get("last_status"),
            "last_detail": row.get("last_detail") or {},
        })
    return {"request_id": context.request_id, "items": items}


@router.put("/{job_key}")
def update_schedule(job_key: str, body: ScheduleUpdate, context=Depends(_MANAGE)) -> dict:
    _known(job_key)
    item = job_schedule_repository.upsert(
        context.org_id, job_key, enabled=body.enabled, run_at=body.run_at or defaults_for(job_key)["run_at"], timezone=body.timezone, updated_by=context.user_id
    )
    return {"request_id": context.request_id, "item": item}


@router.post("/{job_key}/run")
def run_now(job_key: str, context=Depends(_MANAGE)) -> dict:
    _known(job_key)
    return {"request_id": context.request_id, "item": scheduling_service.run_job_now(context.org_id, job_key)}
