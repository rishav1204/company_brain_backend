from __future__ import annotations

from app.modules.erp.reconciliation.services.bank_match_service import bank_match_service
from app.modules.erp.reconciliation.services.exception_service import exception_service
from app.modules.erp.reconciliation.services.reconciliation_service import reconciliation_service


def run_reconciliation_scan(org_id: str) -> dict:
    workbench = bank_match_service.list_workbench(org_id)
    unreconciled_count = len(workbench.get("unreconciled") or [])
    suggestions = reconciliation_service.run_daily_suggestions(org_id)
    try:  # after matching, so only lines nothing matched get drafted
        from app.modules.erp.reconciliation.services.bank_line_drafts import draft_unmatched_lines

        drafts = draft_unmatched_lines(org_id)
    except Exception as exc:
        from app.services.logger import log_event

        log_event("reconciliation.bank_line_drafts.failed", org_id=org_id, error=str(exc)[:300])
        drafts = {"drafted": 0, "error": "draft_failed"}
    exceptions = exception_service.list(org_id, status="open")
    subledger_gl: dict = {}
    try:
        from app.modules.erp.reconciliation.services.subledger_gl_reconciliation_service import (
            subledger_gl_reconciliation_service,
        )

        subledger_gl = subledger_gl_reconciliation_service.run_daily(org_id)
    except Exception:
        subledger_gl = {}
    return {
        "unreconciled_count": unreconciled_count,
        **suggestions,
        "open_exceptions": len(exceptions),
        "bank_line_drafts": drafts,
        "subledger_gl": subledger_gl,
    }
