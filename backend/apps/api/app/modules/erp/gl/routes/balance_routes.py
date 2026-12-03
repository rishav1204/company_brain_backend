from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import build_request_context
from app.modules.erp.gl.security.gl_guard import require_finance_gl_admin
from app.modules.erp.gl.services.balance_service import balance_service

router = APIRouter()


@router.get("/gl/balances")
def list_balances(
    fiscal_period_id: str = Query(...),
    context=Depends(build_request_context),
) -> dict:
    items = balance_service.list_by_period(context.org_id, fiscal_period_id=fiscal_period_id)
    return {"request_id": context.request_id, "items": items}


@router.get("/gl/accounts/{account_id}/balance")
def ledger_balance_as_of(
    account_id: str,
    as_of: str = Query(..., min_length=10, max_length=10),
    context=Depends(build_request_context),
) -> dict:
    try:
        date.fromisoformat(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    try:
        item = balance_service.balance_as_of(context.org_id, account_id=account_id, as_of=as_of)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.post("/gl/balances/{fiscal_period_id}/recompute")
def recompute_balances(fiscal_period_id: str, context=Depends(require_finance_gl_admin)) -> dict:
    item = balance_service.recompute_period(context.org_id, fiscal_period_id=fiscal_period_id)
    return {"request_id": context.request_id, "item": item}

