"""Week 1: daily jobs run once a day, bank events do not re-import, report refresh does not re-trigger itself."""

from __future__ import annotations

from app.modules.platform.events.services import scheduling_service as sched_mod
from app.modules.platform.events.services.scheduling_service import scheduling_service

ORG = "11111111-1111-4111-8111-111111111111"


class _Redis:
    def __init__(self) -> None:
        self.keys: set[str] = set()

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys.add(key)
        return True


def _capture(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(sched_mod.platform_event_service, "publish", lambda **kw: sent.append(kw["event_type"]) or {})
    monkeypatch.setattr(sched_mod.settings, "scheduler_org_ids", "")
    # no schedule rows (defaults), a fixed time after the 06:00 default, and no DB bookkeeping
    from datetime import datetime

    monkeypatch.setattr(sched_mod, "_load_schedules", lambda org: {})
    monkeypatch.setattr(sched_mod, "_local_now", lambda tz: datetime(2026, 12, 24, 9, 0))
    monkeypatch.setattr(sched_mod, "_record", lambda *a, **k: None)
    return sent


def test_daily_jobs_fire_once_per_day_while_scans_fire_each_tick(monkeypatch) -> None:
    sent = _capture(monkeypatch)
    redis = _Redis()
    monkeypatch.setattr("app.services.redis_client.get_redis_client", lambda: redis)
    scheduling_service.run_org_scheduled_emissions(ORG)
    scheduling_service.run_org_scheduled_emissions(ORG)
    assert sent.count("scheduler.sla.scan") == 2
    for daily in (
        "scheduler.reconciliation.daily",
        "scheduler.compliance.daily",
        "scheduler.notifications.digest",
        "scheduler.reports.daily",
        "scheduler.analytics.daily",
        "scheduler.treasury.daily",
        "scheduler.tick",
    ):
        assert sent.count(daily) == 1, daily


def test_without_redis_daily_jobs_do_not_run_every_minute(monkeypatch) -> None:
    sent = _capture(monkeypatch)
    monkeypatch.setattr("app.services.redis_client.get_redis_client", lambda: None)
    scheduling_service.run_org_scheduled_emissions(ORG)
    assert not any(name.endswith(".daily") for name in sent)


def _run_bank_event(monkeypatch, event_type: str, payload: dict):
    from app.modules.erp.banking.services import bank_feed_service as feed_mod
    from app.modules.erp.reconciliation.jobs import auto_match_job
    from app.modules.platform.events.consumers.handlers.legacy_handlers import _consume_treasury_events

    imports: list[dict] = []
    matched: list[str] = []
    monkeypatch.setattr(feed_mod.bank_feed_service, "import_feed", lambda *a, **k: imports.append(k))
    monkeypatch.setattr(auto_match_job, "run_auto_match", lambda org_id, bank_account_id: matched.append(bank_account_id))
    _consume_treasury_events({"event_type": event_type, "org_id": ORG, "payload": payload})
    return imports, matched


def test_transaction_imported_matches_but_does_not_import_again(monkeypatch) -> None:
    imports, matched = _run_bank_event(monkeypatch, "bank.transaction.imported", {"bank_account_id": "ba1", "imported_count": 3})
    assert imports == [] and matched == ["ba1"]


def test_statement_imported_matches_but_does_not_import_again(monkeypatch) -> None:
    imports, matched = _run_bank_event(monkeypatch, "bank.statement.imported", {"bank_account_id": "ba1"})
    assert imports == [] and matched == ["ba1"]


def test_feed_event_imports_then_matches(monkeypatch) -> None:
    rows = [{"amount": 100}]
    imports, matched = _run_bank_event(monkeypatch, "bank.feed.imported", {"bank_account_id": "ba1", "transactions": rows})
    assert len(imports) == 1 and imports[0]["transactions"] == rows and matched == ["ba1"]


def test_report_refresh_does_not_emit_its_own_trigger(monkeypatch) -> None:
    from app.modules.erp.reporting.pipelines import report_refresh_pipeline as pipe

    published: list[str] = []
    monkeypatch.setattr(pipe.reporting_schema_repository, "schema_ready", lambda: True)
    monkeypatch.setattr(pipe, "emit_report_generated", lambda *a, **k: published.append("report.generated"))
    monkeypatch.setattr(pipe, "_period_for", lambda org_id, journal_id: "p-dec")
    refreshed: list[str] = []
    monkeypatch.setattr(
        pipe.materialization_engine,
        "refresh_all_for_period",
        lambda org_id, fiscal_period_id: refreshed.append(fiscal_period_id) or {"fiscal_period_id": fiscal_period_id, "refreshed": []},
    )
    out = pipe.run_refresh(ORG, journal_id="j1")
    assert refreshed == ["p-dec"]
    assert published == ["report.generated"]
    assert out["status"] == "completed"


def test_journal_period_is_used_for_refresh(monkeypatch) -> None:
    from app.modules.erp.fiscal.services.fiscal_period_service import fiscal_period_service
    from app.modules.erp.journals.repositories.journal_repository import journal_repository
    from app.modules.erp.reporting.pipelines import report_refresh_pipeline as pipe

    monkeypatch.setattr(journal_repository, "get", lambda org_id, journal_id: {"posting_date": "2026-11-30", "company_id": "c1"})
    seen: dict = {}

    def find(org_id, posting_date, company_id=None):
        seen.update(posting_date=posting_date, company_id=company_id)
        return {"id": "p-nov"}

    monkeypatch.setattr(fiscal_period_service, "resolve_period_for_date", find)
    assert pipe._period_for(ORG, "j1") == "p-nov"
    assert seen == {"posting_date": "2026-11-30", "company_id": "c1"}


def test_failed_daily_emit_is_retried_next_tick(monkeypatch) -> None:
    import pytest

    redis = _Redis()
    redis.delete = redis.keys.discard
    monkeypatch.setattr("app.services.redis_client.get_redis_client", lambda: redis)
    monkeypatch.setattr(sched_mod.settings, "scheduler_org_ids", "")
    from datetime import datetime

    monkeypatch.setattr(sched_mod, "_load_schedules", lambda org: {})
    monkeypatch.setattr(sched_mod, "_local_now", lambda tz: datetime(2026, 12, 24, 9, 0))
    monkeypatch.setattr(sched_mod, "_record", lambda *a, **k: None)
    calls: list[str] = []

    def publish(**kw):
        calls.append(kw["event_type"])
        if kw["event_type"] == "scheduler.reconciliation.daily" and calls.count(kw["event_type"]) == 1:
            raise RuntimeError("outbox down")
        return {}

    monkeypatch.setattr(sched_mod.platform_event_service, "publish", publish)
    with pytest.raises(RuntimeError):
        scheduling_service.run_org_scheduled_emissions(ORG)
    scheduling_service.run_org_scheduled_emissions(ORG)
    assert calls.count("scheduler.reconciliation.daily") == 2


def test_dunning_reminds_once_per_stage(monkeypatch) -> None:
    from app.modules.erp.accounts_receivable.services import dunning_service as mod

    redis = _Redis()
    monkeypatch.setattr("app.services.redis_client.get_redis_client", lambda: redis)
    invoices = [{"id": "i1", "due_date": "2099-01-01", "status": "sent"}]  # far ahead: pre_due_reminder
    monkeypatch.setattr(mod.ar_invoice_repository, "list_outstanding", lambda org: invoices)
    reminders: list[str] = []
    monkeypatch.setattr(mod, "emit_collection_required", lambda org, invoice_id, stage: reminders.append(stage))
    monkeypatch.setattr(mod.ar_realtime_service, "push_collection_reminder", lambda *a, **k: None)
    for _ in range(3):
        mod.dunning_service.process_due_invoices(ORG)
    assert reminders == ["pre_due_reminder"]


def test_dunning_sends_nothing_without_redis(monkeypatch) -> None:
    from app.modules.erp.accounts_receivable.services import dunning_service as mod

    monkeypatch.setattr("app.services.redis_client.get_redis_client", lambda: None)
    monkeypatch.setattr(mod.ar_invoice_repository, "list_outstanding", lambda org: [{"id": "i1", "due_date": "2099-01-01", "status": "sent"}])
    reminders: list[str] = []
    monkeypatch.setattr(mod, "emit_collection_required", lambda *a, **k: reminders.append("x"))
    mod.dunning_service.process_due_invoices(ORG)
    assert reminders == []


def test_accrual_reversal_key_has_no_date() -> None:
    import inspect

    from app.modules.erp.journals.services import accrual_service

    source = inspect.getsource(accrual_service.AccrualService.process_due_reversals)
    assert "idempotency_key=f\"accrual-reversal:{entry['id']}\"" in source


def test_daily_digest_queues_the_finance_summary_before_sending(monkeypatch) -> None:
    from app.modules.platform.events.consumers.handlers import legacy_handlers
    from app.modules.platform.notifications.services import daily_finance_summary
    from app.modules.platform.notifications.workers import digest_worker

    order: list[str] = []
    monkeypatch.setattr(daily_finance_summary, "queue_for_finance_leads", lambda org: order.append("queue") or 1)
    monkeypatch.setattr(legacy_handlers, "run_digest_batch_for_org", lambda org: order.append("send") or {}, raising=False)
    monkeypatch.setattr(digest_worker, "run_digest_batch_for_org", lambda org: order.append("send") or {})
    legacy_handlers._consume_notification_digest_event({"org_id": ORG, "event_type": "scheduler.notifications.digest"})
    assert order == ["queue", "send"]
