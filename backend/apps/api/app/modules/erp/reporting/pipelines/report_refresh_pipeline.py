from __future__ import annotations

from app.modules.erp.reporting.engine import materialization_engine
from app.modules.erp.reporting.events.report_events import emit_report_generated
from app.modules.erp.reporting.repositories.schema_repository import reporting_schema_repository


def run_refresh(
    org_id: str,
    *,
    fiscal_period_id: str | None = None,
    journal_id: str | None = None,
    trace_id: str | None = None,
    scheduled: bool = False,
) -> dict:
    if not reporting_schema_repository.schema_ready():
        return {"status": "skipped", "reason": "schema_not_ready"}
    # Do not emit reports.refresh.requested here: its consumer calls run_refresh, which looped forever.
    if not fiscal_period_id and not journal_id:
        result = _refresh_today(org_id)
        # the daily job says so, so the analytics consumer can leave it to the scheduled analytics run
        emit_report_generated(org_id, report_type="refresh_daily" if scheduled else "refresh_all", trace_id=trace_id)
        return {"status": "completed", **result}
    fiscal_period_id = fiscal_period_id or _period_for(org_id, journal_id)
    if fiscal_period_id:
        result = materialization_engine.refresh_all_for_period(org_id, fiscal_period_id=fiscal_period_id)
    else:
        from datetime import date

        as_of = date.today().isoformat()
        result = {
            "refreshed": [
                materialization_engine.refresh_ap_aging(org_id, as_of_date=as_of),
                materialization_engine.refresh_ar_aging(org_id, as_of_date=as_of),
            ]
        }
    emit_report_generated(org_id, report_type="refresh_all", trace_id=trace_id)
    return {"status": "completed", **result}


def _refresh_today(org_id: str) -> dict:
    """The daily refresh: statements for every company's current period (one lookup picked only one
    company in multi-company orgs), then AP/AR ageing once."""
    from datetime import date

    from app.modules.erp.fiscal.repositories.fiscal_period_repository import fiscal_period_repository

    today = date.today().isoformat()
    period_ids = fiscal_period_repository.list_ids_for_date(org_id, on_date=today)
    refreshed = []
    for period_id in period_ids:
        refreshed += [
            materialization_engine.refresh_trial_balance(org_id, fiscal_period_id=period_id),
            materialization_engine.refresh_pnl(org_id, fiscal_period_id=period_id),
            materialization_engine.refresh_balance_sheet(org_id, fiscal_period_id=period_id),
        ]
    refreshed += [
        materialization_engine.refresh_ap_aging(org_id, as_of_date=today),
        materialization_engine.refresh_ar_aging(org_id, as_of_date=today),
    ]
    return {"fiscal_period_ids": period_ids, "periods": len(period_ids), "refreshed": refreshed}


def _period_for(org_id: str, journal_id: str | None) -> str | None:
    """The period of the posted journal, else the period containing today. None when no period matches."""
    from datetime import date

    from app.modules.erp.fiscal.services.fiscal_period_service import fiscal_period_service

    posting_date = date.today().isoformat()
    company_id = None
    if journal_id:
        from app.modules.erp.journals.repositories.journal_repository import journal_repository

        journal = journal_repository.get(org_id, journal_id=journal_id) or {}
        posting_date = str(journal.get("posting_date") or posting_date)
        company_id = journal.get("company_id")
    period = fiscal_period_service.resolve_period_for_date(org_id, posting_date=posting_date, company_id=company_id)
    return str(period["id"]) if period and period.get("id") else None
