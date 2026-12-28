"""Fiscal period lookup against the real database, on the seeded test tenant (scripts/seed_test_tenant.py).

Company 1: this year Apr-Sep hard-locked, the last two closed months soft-locked, this month open.
Company 2: every month before this one hard-locked. Skipped when the tenant is not seeded.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

ORG = "44444444-4444-4444-8444-444444444444"
COMPANY1 = "c4440001-0001-4001-8001-000000000001"
COMPANY2 = "c4440001-0001-4001-8001-000000000002"
THIS_MONTH = date.today().replace(day=1)
LAST_MONTH = THIS_MONTH - timedelta(days=1)


@pytest.fixture(scope="module")
def find():
    from app.modules.erp.fiscal.repositories.fiscal_period_repository import fiscal_period_repository

    try:
        if not fiscal_period_repository.find_for_date(ORG, posting_date=THIS_MONTH.isoformat(), company_id=COMPANY2):
            pytest.skip("test tenant not seeded")
    except Exception as exc:  # no database configured
        pytest.skip(f"database unavailable: {exc}")

    def lookup(day: date, company: str | None):
        row = fiscal_period_repository.find_for_date(ORG, posting_date=day.isoformat(), company_id=company)
        return row and row["lock_status"]

    return lookup


def test_each_company_sees_its_own_lock(find) -> None:
    assert find(THIS_MONTH, COMPANY1) == "open"
    assert find(LAST_MONTH, COMPANY1) == "soft_locked"
    assert find(LAST_MONTH, COMPANY2) == "hard_locked"


def test_without_a_company_the_strictest_lock_wins(find) -> None:
    assert find(LAST_MONTH, None) == "hard_locked"  # company 2 is hard-locked, company 1 only soft
    assert find(THIS_MONTH, None) == "open"


def test_a_date_with_no_period_is_not_open(find) -> None:
    assert find(date(2035, 1, 1), None) is None


def test_posting_validation_follows_the_lookup(find) -> None:
    from app.modules.erp.fiscal.services.posting_validation_service import posting_validation_service as svc

    assert svc.is_period_open_for_date(ORG, THIS_MONTH.isoformat())
    assert not svc.is_period_open_for_date(ORG, LAST_MONTH.isoformat())
    assert not svc.is_period_open_for_date(ORG, "2035-01-01")
