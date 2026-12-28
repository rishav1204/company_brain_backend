"""Licence states, the read-only gate, and the per-org user limit."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.modules.platform.billing.services import licence_service as ls

NOW = datetime(2027, 3, 1, 12, tzinfo=timezone.utc)


def test_states():
    assert ls.licence_state(None, NOW)["status"] == "active"  # no subscription: never locks
    assert ls.licence_state({"valid_until": None}, NOW)["status"] == "active"
    s = ls.licence_state({"valid_until": NOW + timedelta(days=10), "grace_days": 15}, NOW)
    assert (s["status"], s["days_left"]) == ("active", 10)
    s = ls.licence_state({"valid_until": NOW - timedelta(days=5), "grace_days": 15}, NOW)
    assert (s["status"], s["days_left"]) == ("grace", 10)
    s = ls.licence_state({"valid_until": NOW - timedelta(days=16), "grace_days": 15}, NOW)
    assert (s["status"], s["days_left"]) == ("read_only", 0)
    assert ls.licence_state({"valid_until": NOW - timedelta(seconds=1), "grace_days": 0}, NOW)["status"] == "read_only"


def test_gate_blocks_writes_only_when_read_only(monkeypatch):
    state = {"status": "read_only", "valid_until": "2027-01-31T18:29:59+00:00"}
    monkeypatch.setattr(ls.licence_service, "state", lambda org_id: state)
    with pytest.raises(HTTPException) as exc:
        ls.licence_service.gate("POST", "/api/v1/erp/ap/invoices", "org-1")
    assert exc.value.status_code == 402 and "2027-01-31" in exc.value.detail
    ls.licence_service.gate("GET", "/api/v1/erp/ap/invoices", "org-1")  # reading stays open
    ls.licence_service.gate("POST", "/api/v1/auth/logout", "org-1")  # signing out
    ls.licence_service.gate("POST", "/api/v1/finance-os/copilot/chat", "org-1")  # asking questions
    state["status"] = "grace"
    ls.licence_service.gate("POST", "/api/v1/erp/ap/invoices", "org-1")  # grace keeps full use


def test_org_user_count_overrides_plan(monkeypatch):
    import importlib

    us = importlib.import_module("app.modules.platform.billing.services.usage_service")

    monkeypatch.setattr(us.subscription_service, "get_subscription", lambda org_id: {"plan_key": "finance_starter", "max_users": 12})
    assert us.usage_service.get_limit("org-1", "max_users") == 12
    monkeypatch.setattr(us.subscription_service, "get_subscription", lambda org_id: {"plan_key": "finance_starter", "max_users": None})
    monkeypatch.setattr(us.subscription_service, "get_plan_key", lambda org_id: "finance_starter")
    monkeypatch.setattr(us.plan_service, "get_plan_limit", lambda plan, code: 5)
    assert us.usage_service.get_limit("org-1", "max_users") == 5
