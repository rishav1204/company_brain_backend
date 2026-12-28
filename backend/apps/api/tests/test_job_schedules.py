from __future__ import annotations

from datetime import datetime

import pytest

from app.modules.platform.events.services import scheduling_service as mod
from app.modules.platform.events.services.scheduling_service import SchedulingService


@pytest.fixture
def svc(monkeypatch):
    s = SchedulingService()
    calls, records, claims = [], [], []
    for name in ("emit_sla_scan", "emit_escalation_scan"):
        monkeypatch.setattr(s, name, lambda org: None)
    monkeypatch.setattr(s, "_daily_jobs", lambda: tuple((k, (lambda org, k=k: calls.append(k))) for k in ("reconciliation", "reports", "tick")))
    monkeypatch.setattr(mod.settings, "scheduler_org_ids", "")
    monkeypatch.setattr(mod, "_record", lambda org, job, status, detail=None: records.append((job, status)))
    monkeypatch.setattr(mod, "_claim_daily", lambda org, job, day: claims.append((job, day)) or f"k:{job}:{day}")
    s.calls, s.records, s.claims = calls, records, claims
    return s


def _at(monkeypatch, hh_mm: str, day: str = "2026-12-24"):
    monkeypatch.setattr(mod, "_local_now", lambda tz: datetime.fromisoformat(f"{day}T{hh_mm}:00"))


def test_defaults_run_each_job_at_its_own_local_time(monkeypatch, svc) -> None:
    monkeypatch.setattr(mod, "_load_schedules", lambda org: {})
    _at(monkeypatch, "04:59")
    svc.run_org_scheduled_emissions("org")
    assert svc.calls == []
    _at(monkeypatch, "05:30")
    svc.run_org_scheduled_emissions("org")
    assert svc.calls == ["reconciliation", "tick"]  # reports default to 06:15
    _at(monkeypatch, "06:15")
    svc.run_org_scheduled_emissions("org")
    assert svc.calls == ["reconciliation", "tick", "reconciliation", "reports", "tick"]  # claim fake never refuses
    assert ("reconciliation", "20261224") in svc.claims  # claimed per local day
    assert ("reports", "queued") in svc.records


def test_disabled_and_custom_time(monkeypatch, svc) -> None:
    monkeypatch.setattr(mod, "_load_schedules", lambda org: {
        "reports": {"enabled": False, "run_at": "01:00", "timezone": "Asia/Kolkata"},
        "reconciliation": {"enabled": True, "run_at": "22:30", "timezone": "Asia/Kolkata", "last_status": None},
    })
    _at(monkeypatch, "07:00")
    svc.run_org_scheduled_emissions("org")
    assert svc.calls == ["tick"]  # reports off, reconciliation not due until 22:30
    _at(monkeypatch, "22:30")
    svc.run_org_scheduled_emissions("org")
    assert svc.calls == ["tick", "reconciliation", "tick"]  # the real claim stops the second tick; stubbed here


def test_run_now(monkeypatch, svc) -> None:
    assert svc.run_job_now("org", "reports") == {"job_key": "reports", "status": "queued"}
    assert svc.calls == ["reports"] and svc.records[-1] == ("reports", "queued")
    with pytest.raises(ValueError):
        svc.run_job_now("org", "nope")


def test_bad_timezone_falls_back() -> None:
    assert mod._local_now("Not/AZone").tzinfo is not None


def test_default_times_run_the_summary_after_the_jobs_it_reports_on() -> None:
    from app.modules.platform.events.repositories.job_schedule_repository import defaults_for
    from app.modules.platform.events.services.scheduling_service import JOBS

    at = {job: defaults_for(job)["run_at"] for job in JOBS}
    assert at["tick"] < at["reconciliation"] < at["reports"] < at["notification_digest"]
    assert max(at.values()) == at["notification_digest"]
