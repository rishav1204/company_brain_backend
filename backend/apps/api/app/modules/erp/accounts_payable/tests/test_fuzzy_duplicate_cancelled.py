from unittest.mock import patch

from app.modules.erp.accounts_payable.services.duplicate_invoice_service import duplicate_invoice_service

_SVC = "app.modules.erp.accounts_payable.services.duplicate_invoice_service.invoice_repository"


def _check(existing: dict) -> dict:
    with patch(_SVC) as repo:
        repo.list.return_value = [existing]
        return duplicate_invoice_service.check_fuzzy_duplicate(
            "org", vendor_id="v1", invoice_number="NEW-1", total_amount=11800, invoice_date="2026-12-30"
        )


def test_cancelled_bill_does_not_block_a_new_one() -> None:
    old = {"id": "i1", "invoice_number": "OLD-1", "invoice_date": "2026-12-30", "total_amount": 11800, "status": "cancelled"}
    assert _check(old)["duplicate"] is False


def test_live_bill_still_flags_probable_duplicate() -> None:
    old = {"id": "i1", "invoice_number": "OLD-1", "invoice_date": "2026-12-29", "total_amount": 11800, "status": "draft"}
    assert _check(old)["duplicate"] is True
