"""Crawl findings: recurring run-due lost the template's company; long return periods crashed the insert."""

import pytest
from pydantic import ValidationError

from app.modules.erp.compliance.schemas.compliance_schema import ObligationCreate
from app.modules.erp.journals.services import recurring_journal_service as svc


def test_run_due_uses_template_company_when_json_has_none(monkeypatch):
    seen = {}
    template = {"id": "t1", "company_id": "c1", "frequency": "monthly", "template_name": "Rent", "journal_template": {"lines": []}}
    monkeypatch.setattr(svc.recurring_repository, "list_due", lambda *a, **k: [template])
    monkeypatch.setattr(svc.recurring_repository, "advance_next_run", lambda *a, **k: None)
    monkeypatch.setattr(svc.approval_service, "submit_for_approval", lambda *a, **k: None)

    def fake_create_draft(org_id, **kwargs):
        seen.update(kwargs)
        return {"journal": {"id": "j1"}}

    monkeypatch.setattr(svc.journal_service, "create_draft", fake_create_draft)
    out = svc.RecurringJournalService().run_due("org", as_of_date="2026-12-01")
    assert seen["company_id"] == "c1"
    assert out == [{"recurring_id": "t1", "journal_id": "j1"}]


def test_obligation_return_period_is_capped_at_column_width():
    ObligationCreate(compliance_code="GST", title="x", due_date="2026-12-01", return_period="2026-03")
    with pytest.raises(ValidationError):
        ObligationCreate(compliance_code="GST", title="x", due_date="2026-12-01", return_period="x" * 17)
