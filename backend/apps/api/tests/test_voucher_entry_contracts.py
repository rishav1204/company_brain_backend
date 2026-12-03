from contextlib import contextmanager

import pytest

from app.modules.erp.gl.services.balance_service import closing_from_totals
from app.modules.erp.vouchers.services.voucher_service import voucher_service
from app.modules.erp.vouchers.services.voucher_suggestion_service import rank_voucher_suggestions


def test_closing_follows_posting_sign() -> None:
    debit_nature = closing_from_totals(nature="debit", debit_total=100, credit_total=40)
    assert debit_nature == {"closing_balance": 60.0, "balance_side": "Dr", "nature": "debit"}
    credit_nature = closing_from_totals(nature="credit", debit_total=10, credit_total=25)
    assert credit_nature["closing_balance"] == 15.0
    assert credit_nature["balance_side"] == "Cr"
    overdrawn = closing_from_totals(nature="debit", debit_total=5, credit_total=20)
    assert overdrawn["balance_side"] == "Cr"
    assert overdrawn["closing_balance"] == 15.0


def test_suggestion_confidence_stays_below_prefill_until_three_lines() -> None:
    one = rank_voucher_suggestions(
        [{"account_id": "a", "account_code": "1000", "account_name": "Cash", "voucher_id": "v", "voucher_number": "PAY-1", "voucher_date": "2026-12-01", "narration": "rent", "debit_amount": 1, "credit_amount": 0}]
    )
    assert one[0]["confidence"] == 0.6
    assert one[0]["evidence"][0]["voucher_number"] == "PAY-1"
    rows = []
    for index in range(4):
        rows.append({"account_id": "a", "account_code": "5000", "account_name": "Rent", "voucher_id": str(index), "voucher_number": f"P-{index}", "voucher_date": "2026-12-01", "narration": None, "debit_amount": 10, "credit_amount": 0})
    rows.append({"account_id": "b", "account_code": "5100", "account_name": "Other", "voucher_id": "x", "voucher_number": "P-x", "voucher_date": "2026-12-01", "narration": None, "debit_amount": 1, "credit_amount": 0})
    ranked = rank_voucher_suggestions(rows)
    assert ranked[0]["account_id"] == "a"
    assert ranked[0]["confidence"] == 0.8
    assert "4 of the last 5" in ranked[0]["reason"]
    assert len(ranked[0]["evidence"]) == 3


def test_update_draft_rejects_posted_and_projected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        voucher_service,
        "get",
        lambda org_id, voucher_id: {"voucher": {"status": "posted", "metadata": {}}, "lines": []},
    )
    with pytest.raises(ValueError, match="draft or validated"):
        voucher_service.update_draft("org", voucher_id="v", narration_set=True, narration="x")

    monkeypatch.setattr(
        voucher_service,
        "get",
        lambda org_id, voucher_id: {"voucher": {"status": "draft", "metadata": {"projected": True}}, "lines": []},
    )
    with pytest.raises(ValueError, match="Projected"):
        voucher_service.update_draft("org", voucher_id="v", narration_set=True, narration="x")


def test_update_draft_demotes_validated_and_replaces_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = {
        "voucher": {"status": "validated", "metadata": {}, "total_amount": 10},
        "lines": [{"account_id": "old", "debit_amount": 10, "credit_amount": 0}],
    }
    calls: dict = {}

    def get(org_id, voucher_id):
        return stored

    @contextmanager
    def conn():
        yield object()

    monkeypatch.setattr(voucher_service, "get", get)
    monkeypatch.setattr("app.modules.erp.vouchers.services.voucher_service.get_db_conn", conn)
    monkeypatch.setattr("app.modules.erp.vouchers.services.voucher_service.set_rls_org", lambda *args, **kwargs: None)
    monkeypatch.setattr(voucher_service, "_audit", lambda *args, **kwargs: None)

    def replace(conn_obj, org_id, voucher_id, lines):
        calls["lines"] = lines

    def header(conn_obj, org_id, voucher_id, voucher_date, narration, narration_set, total_amount, status):
        calls["status"] = status
        calls["total"] = total_amount
        stored["voucher"]["status"] = status

    monkeypatch.setattr(
        "app.modules.erp.vouchers.services.voucher_service.voucher_line_repository.replace_lines_conn",
        replace,
    )
    monkeypatch.setattr(
        "app.modules.erp.vouchers.services.voucher_service.voucher_repository.update_header_conn",
        header,
    )
    voucher_service.update_draft(
        "org",
        voucher_id="v",
        lines=[
            {"account_id": "bank", "debit_amount": 0, "credit_amount": 25},
            {"account_id": "rent", "debit_amount": 25, "credit_amount": 0},
        ],
    )
    assert calls["status"] == "draft"
    assert calls["total"] == 25
    assert calls["lines"][0]["account_id"] == "bank"
