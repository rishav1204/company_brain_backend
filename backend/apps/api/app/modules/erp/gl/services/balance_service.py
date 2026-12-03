from __future__ import annotations

from app.modules.erp.coa.repositories.account_group_repository import account_group_repository
from app.modules.erp.coa.repositories.account_repository import account_repository
from app.modules.erp.gl.repositories.balance_repository import balance_repository
from app.services.db import get_db_conn, set_rls_org


def closing_from_totals(*, nature: str, debit_total: float, credit_total: float) -> dict:
    """Same sign as posting: debit-nature ledgers close at debit minus credit."""
    natural = (nature or "debit").strip().lower()
    if natural != "credit":
        natural = "debit"
    signed = (debit_total - credit_total) if natural == "debit" else (credit_total - debit_total)
    if signed < 0:
        side = "Cr" if natural == "debit" else "Dr"
    else:
        side = "Dr" if natural == "debit" else "Cr"
    return {
        "closing_balance": round(abs(signed), 2),
        "balance_side": side,
        "nature": natural,
    }


class BalanceService:
    def list_by_period(self, org_id: str, *, fiscal_period_id: str) -> list[dict]:
        return balance_repository.list_by_period(org_id, fiscal_period_id=fiscal_period_id)

    def balance_as_of(self, org_id: str, *, account_id: str, as_of: str) -> dict:
        account = account_repository.get(org_id, account_id=account_id)
        if not account:
            raise ValueError("Ledger not found")
        group = account_group_repository.get(org_id, group_id=str(account.get("group_id") or "")) or {}
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COALESCE(SUM(debit_amount), 0)::float8 AS debit_total,
                           COALESCE(SUM(credit_amount), 0)::float8 AS credit_total
                    FROM erp.ledger_entries
                    WHERE org_id = %s::uuid
                      AND account_id = %s::uuid
                      AND posting_date <= %s::date
                    """,
                    (org_id, account_id, as_of),
                )
                totals = dict(cur.fetchone() or {})
        debit_total = float(totals.get("debit_total") or 0)
        credit_total = float(totals.get("credit_total") or 0)
        closed = closing_from_totals(
            nature=str(group.get("nature") or "debit"),
            debit_total=debit_total,
            credit_total=credit_total,
        )
        return {
            "account_id": account_id,
            "account_code": account.get("account_code"),
            "account_name": account.get("account_name"),
            "as_of": as_of,
            "debit_total": round(debit_total, 2),
            "credit_total": round(credit_total, 2),
            **closed,
        }

    def recompute_period(self, org_id: str, *, fiscal_period_id: str) -> dict:
        count = balance_repository.recompute_period(org_id, fiscal_period_id=fiscal_period_id)
        return {"fiscal_period_id": fiscal_period_id, "recomputed_rows": count}


balance_service = BalanceService()

