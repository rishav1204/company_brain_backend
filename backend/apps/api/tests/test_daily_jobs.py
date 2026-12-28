from __future__ import annotations

from datetime import date, timedelta

from app.modules.platform.events.consumers.handlers import legacy_handlers as lh
from app.modules.platform.events.services import scheduling_service


def test_failing_step_is_recorded_and_the_rest_still_run(monkeypatch) -> None:
    recorded, ran = [], []
    monkeypatch.setattr(scheduling_service, "_record", lambda org, job, status, detail=None: recorded.append((job, status, detail)))

    def boom():
        raise RuntimeError("period locked")

    out = lh._run_daily_job("org", "tick", {
        "a": lambda: ran.append("a") or [1, 2, 3],
        "b": boom,
        "c": lambda: ran.append("c") or {"posted": 2, "rows": [1]},
    })
    assert ran == ["a", "c"]
    job, status, detail = recorded[0]
    assert (job, status) == ("tick", "failed")
    assert detail["steps"] == {"a": {"count": 3}, "c": {"posted": 2, "rows": {"count": 1}}}  # small and JSON-safe
    nested = lh._step_summary({"snapshot": {"available_cash": 95.5, "deep": {"x": 1}}, "forecast": {"saved": 5}})
    assert nested == {"snapshot": {"available_cash": 95.5}, "forecast": {"saved": 5}}
    assert detail["failed"]["b"].startswith("RuntimeError: period locked") and out["failed"]


def test_clean_run_is_completed(monkeypatch) -> None:
    recorded = []
    monkeypatch.setattr(scheduling_service, "_record", lambda org, job, status, detail=None: recorded.append(status))
    lh._run_daily_job("org", "reports", {"refresh": lambda: None})
    assert recorded == ["completed"]


def test_overdue_ap_invoice_is_announced_once_per_due_date(monkeypatch) -> None:
    from app.modules.erp.accounts_payable.events import ap_events
    from app.modules.erp.accounts_payable.repositories.invoice_repository import invoice_repository

    past = (date.today() - timedelta(days=3)).isoformat()
    future = (date.today() + timedelta(days=3)).isoformat()
    monkeypatch.setattr(invoice_repository, "list_outstanding", lambda org: [
        {"id": "i1", "due_date": past},            # already announced for this date
        {"id": "i2", "due_date": past},            # new
        {"id": "i3", "due_date": future},          # not due
        {"id": "i4", "due_date": date.today().isoformat()},  # announced before for an older due date
    ])
    monkeypatch.setattr(lh, "_announced_invoice_due", lambda org, ids: {("i1", past), ("i4", "2026-01-01")})
    sent = []
    monkeypatch.setattr(ap_events, "emit_invoice_due", lambda org, *, invoice_id, due_date: sent.append(invoice_id))
    lh._emit_ap_invoice_due_events("org")
    assert sent == ["i2", "i4"]


def test_dunning_does_not_re_announce_invoices_already_overdue(monkeypatch) -> None:
    from app.modules.erp.accounts_receivable.services import dunning_service as mod

    past = (date.today() - timedelta(days=10)).isoformat()
    monkeypatch.setattr(mod.ar_invoice_repository, "list_outstanding", lambda org: [
        {"id": "a", "due_date": past, "status": "overdue"},
        {"id": "b", "due_date": past, "status": "issued"},
    ])
    marked, announced = [], []
    monkeypatch.setattr(mod.ar_invoice_repository, "set_status", lambda org, *, invoice_id, status: marked.append(invoice_id))
    monkeypatch.setattr(mod, "emit_invoice_overdue", lambda org, *, invoice_id, due_date: announced.append(invoice_id))
    monkeypatch.setattr(mod, "_first_time_at_stage", lambda org, iid, stage: False)
    mod.dunning_service.process_due_invoices("org")
    assert marked == announced == ["b"]


def test_ar_outstanding_list_returns_status() -> None:
    import inspect

    from app.modules.erp.accounts_receivable.repositories.invoice_repository import ar_invoice_repository

    # dunning relies on it: without the column every overdue invoice looked new every day
    assert "due_date::text, status," in inspect.getsource(ar_invoice_repository.list_outstanding)


def test_daily_report_refresh_covers_every_company_period(monkeypatch) -> None:
    from app.modules.erp.fiscal.repositories.fiscal_period_repository import fiscal_period_repository
    from app.modules.erp.reporting.pipelines import report_refresh_pipeline as pipe

    calls = []
    monkeypatch.setattr(pipe.reporting_schema_repository, "schema_ready", lambda: True)
    monkeypatch.setattr(fiscal_period_repository, "list_ids_for_date", lambda org, on_date: ["p-company-a", "p-company-b"])
    for name in ("refresh_trial_balance", "refresh_pnl", "refresh_balance_sheet"):
        monkeypatch.setattr(pipe.materialization_engine, name, lambda org, fiscal_period_id, n=name: calls.append((n, fiscal_period_id)))
    for name in ("refresh_ap_aging", "refresh_ar_aging"):
        monkeypatch.setattr(pipe.materialization_engine, name, lambda org, as_of_date, n=name: calls.append((n, None)))
    monkeypatch.setattr(pipe, "emit_report_generated", lambda *a, **k: None)

    out = pipe.run_refresh("org")
    assert out["periods"] == 2
    assert ("refresh_pnl", "p-company-a") in calls and ("refresh_balance_sheet", "p-company-b") in calls
    assert [c for c in calls if c[0] == "refresh_ar_aging"] == [("refresh_ar_aging", None)]  # ageing once, not per period


def test_statements_fall_back_to_account_type_and_balance(monkeypatch) -> None:
    from app.modules.erp.reporting.engine import aggregation_engine as agg

    balances = [  # natural signs, as erp.account_balances stores them; debits = credits overall
        {"account_id": "bank", "account_type": "asset", "closing_balance": 1000},
        {"account_id": "ap", "account_type": "liability", "closing_balance": 300},
        {"account_id": "capital", "account_type": "equity", "closing_balance": 500},
        {"account_id": "sales", "account_type": "revenue", "closing_balance": 900},
        {"account_id": "rent", "account_type": "expense", "closing_balance": 700},
    ]
    monkeypatch.setattr(agg.balance_repository, "list_by_period", lambda org, fiscal_period_id, limit: balances)
    monkeypatch.setattr(agg.mapping_repository, "list_financial_mappings", lambda org, limit: [
        {"account_id": "rent", "statement_type": "profit_loss", "reporting_category": "expense_occupancy"},
    ])
    pnl = {r["reporting_category"]: r["amount"] for r in agg.aggregate_statement("o", fiscal_period_id="p", statement_type="profit_loss")}
    assert pnl == {"revenue": 900, "expense_occupancy": 700}  # mapped kept, unmapped by type, no double count
    bs = {r["reporting_category"]: r["amount"] for r in agg.aggregate_statement("o", fiscal_period_id="p", statement_type="balance_sheet")}
    equity = sum(v for k, v in bs.items() if "equity" in k)
    assert bs["assets"] == bs["liabilities"] + equity == 1000  # 300 + 500 capital + 200 current earnings


def test_existing_compliance_obligations_are_not_announced_again(monkeypatch) -> None:
    from app.modules.erp.compliance.services import obligation_service as mod
    from app.modules.erp.compliance.services.reminder_service import reminder_service

    rules = [{"compliance_type_id": "t", "compliance_code": "GST_GSTR1", "frequency": "monthly", "due_day": 11, "month_offset": 1}]
    monkeypatch.setattr(mod.obligation_service, "ensure_rules", lambda org: None)
    monkeypatch.setattr(mod.compliance_rule_repository, "list", lambda org: rules)
    rows = iter([{"id": "new", "inserted": True}, {"id": "old", "inserted": False}])
    monkeypatch.setattr(mod.compliance_obligation_repository, "create", lambda org, **f: next(rows))
    announced, scheduled = [], []
    monkeypatch.setattr(mod, "emit_compliance_obligation_created", lambda org, *, obligation_id, compliance_code: announced.append(obligation_id))
    monkeypatch.setattr(reminder_service, "schedule_for_obligation", lambda org, *, obligation_id, rule, due_date: scheduled.append(obligation_id))

    out = mod.obligation_service.generate_for_periods("org", periods=["2027-01", "2027-02"])
    assert (out["generated"], out["already_present"]) == (1, 1)
    assert announced == scheduled == ["new"]


class _SummaryCursor:
    def __init__(self, row):
        self.row = row

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        pass

    def fetchone(self):
        return self.row


class _SummaryConn:
    def __init__(self, row):
        self.row = row

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return _SummaryCursor(dict(self.row))


def _summary_row(**over):
    row = {k: 0 for k in (
        "ap_waiting_n", "ap_waiting_amt", "ap_due_n", "ap_due_amt", "ap_overdue_n", "ap_overdue_amt",
        "ar_overdue_n", "ar_overdue_amt", "bank_open_n", "bank_new_n", "bank_drafts_n", "bank_drafts_amt",
        "bank_auto_n", "bank_auto_amt", "journals_open_n", "jobs_ran_n")}
    row.update(month_revenue=1000, month_expense=1500, cash_in_bank=5000, jobs_failed="", previous=None)
    row.update(over)
    return row


def test_morning_summary_reports_pnl_cash_change_and_failed_jobs(monkeypatch) -> None:
    from app.modules.platform.notifications.services import daily_finance_summary as dfs

    monkeypatch.setattr(dfs, "set_rls_org", lambda conn, org: None)
    first = _summary_row(jobs_ran_n=6)
    monkeypatch.setattr(dfs, "get_db_conn", lambda: _SummaryConn(first))
    out = dfs.build("org")
    lines = out["text"].splitlines()
    assert lines[0] == "This month so far: revenue ₹1,000.00, expenses ₹1,500.00, loss ₹500.00"  # no previous: no change shown
    assert lines[1] == "Cash in bank per your books: ₹5,000.00"
    assert lines[2] == "Overnight jobs: all 6 completed."
    assert out["figures"]["month_profit"] == "-500.0" and out["figures"]["cash_in_bank"] == "5000"

    # next day: yesterday's figures come back from the queued summary
    second = _summary_row(month_revenue=3000, cash_in_bank=5000, jobs_failed="reports, treasury",
                          previous=out["figures"])
    monkeypatch.setattr(dfs, "get_db_conn", lambda: _SummaryConn(second))
    lines = dfs.build("org")["text"].splitlines()
    assert lines[0].endswith("profit ₹1,500.00 (up ₹2,000.00 since yesterday)")
    assert lines[1].endswith("(no change since yesterday)")
    assert lines[2].startswith("Overnight jobs that failed: reports, treasury.")


def test_ensure_rls_org_reuses_the_callers_tenant_inside_a_transaction(monkeypatch) -> None:
    from types import SimpleNamespace

    from psycopg import pq

    from app.services import db

    calls = []
    monkeypatch.setattr(db, "set_rls_org", lambda conn, org: calls.append(org))
    db.ensure_rls_org(SimpleNamespace(pgconn=SimpleNamespace(transaction_status=pq.TransactionStatus.INTRANS)), "o1")
    assert calls == []  # caller already set it: no extra round trip
    db.ensure_rls_org(SimpleNamespace(pgconn=SimpleNamespace(transaction_status=pq.TransactionStatus.IDLE)), "o2")
    db.ensure_rls_org(SimpleNamespace(), "o3")  # test doubles without a pgconn
    assert calls == ["o2", "o3"]


def test_rupees_use_indian_grouping() -> None:
    from app.modules.platform.notifications.services.daily_finance_summary import _inr

    assert _inr(8855508.51) == "₹88,55,508.51"
    assert _inr(29886198.56) == "₹2,98,86,198.56"
    assert _inr(-396841.88) == "-₹3,96,841.88"
    assert [_inr(0), _inr(999), _inr(1000), _inr(None)] == ["₹0.00", "₹999.00", "₹1,000.00", "₹0.00"]


def test_daily_report_refresh_does_not_also_start_analytics(monkeypatch) -> None:
    import app.modules.finance_os.analytics.pipelines.analytics_refresh_pipeline as arp

    ran = []
    monkeypatch.setattr(arp, "run_refresh", lambda org, **k: ran.append(org))
    lh._consume_analytics_refresh({"org_id": "o-daily", "event_type": "report.generated", "payload": {"report_type": "refresh_daily"}})
    lh._consume_analytics_refresh({"org_id": "o-daily", "event_type": "scheduler.analytics.daily", "payload": {}})
    assert ran == []
    lh._consume_analytics_refresh({"org_id": "o-adhoc", "event_type": "report.generated", "payload": {"report_type": "refresh_all"}})
    assert ran == ["o-adhoc"]


def test_moved_compliance_due_date_replaces_unsent_reminders(monkeypatch) -> None:
    from app.modules.erp.compliance.services import obligation_service as mod
    from app.modules.erp.compliance.services import reminder_service as rs

    rules = [{"compliance_type_id": "t", "compliance_code": "GST_GSTR1", "frequency": "monthly", "due_day": 11, "month_offset": 1}]
    monkeypatch.setattr(mod.obligation_service, "ensure_rules", lambda org: None)
    monkeypatch.setattr(mod.compliance_rule_repository, "list", lambda org: rules)
    # 2027-01 is due 2027-02-11: one row still has it, one was on an older date
    rows = iter([{"id": "same", "inserted": False, "previous_due_date": "2027-02-11"},
                 {"id": "moved", "inserted": False, "previous_due_date": "2027-03-20"}])
    monkeypatch.setattr(mod.compliance_obligation_repository, "create", lambda org, **f: next(rows))
    deleted, created = [], []
    monkeypatch.setattr(rs.compliance_reminder_repository, "delete_unsent", lambda org, *, obligation_id: deleted.append(obligation_id) or 5)
    monkeypatch.setattr(rs.compliance_reminder_repository, "create", lambda org, *, obligation_id, reminder_date: created.append((obligation_id, reminder_date)))

    out = mod.obligation_service.generate_for_periods("org", periods=["2027-01", "2027-02"])
    assert (out["generated"], out["already_present"], out["rescheduled"]) == (0, 2, 1)
    assert deleted == ["moved"]
    assert created and {o for o, _ in created} == {"moved"}
