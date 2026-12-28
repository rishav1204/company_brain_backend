from __future__ import annotations

from app.services.logger import log_event


def process_reconciliation_event(org_id: str, envelope: dict) -> dict:
    payload = envelope.get("payload", {}) if isinstance(envelope.get("payload"), dict) else {}
    log_event("platform.reconciliation.daily", org_id=org_id, job=payload.get("job"))
    from app.modules.workflows.services.scheduled_workflow_service import scheduled_workflow_service

    started = scheduled_workflow_service.run_due(org_id, trace_id=str(envelope.get("trace_id", "")))
    from app.modules.platform.events.services.scheduling_service import _record

    try:
        from app.modules.erp.reconciliation.jobs.reconciliation_scan_job import run_reconciliation_scan

        from app.services.request_memo import memo_scope

        with memo_scope():
            scan = run_reconciliation_scan(org_id)
        drafts = scan.get("bank_line_drafts") or {}
        _record(org_id, "reconciliation", "completed", {
            "unreconciled": scan.get("unreconciled_count"),
            "drafted": drafts.get("drafted"),
            "left_for_review": drafts.get("left_for_review"),
            "open_exceptions": scan.get("open_exceptions"),
        })
    except Exception as exc:
        scan = {}
        _record(org_id, "reconciliation", "failed", {"error": str(exc)[:300]})
    return {"status": "completed", "started_count": len(started), **scan}
