from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from datetime import date
from uuid import UUID

from app.modules.erp.vouchers.schemas.voucher_schema import (
    VoucherApproveRequest,
    VoucherCreateRequest,
    VoucherSuggestRequest,
    VoucherUpdateRequest,
)
from app.modules.erp.vouchers.security.voucher_guard import require_voucher_admin, require_voucher_read
from app.modules.erp.vouchers.services.voucher_service import voucher_service
from app.modules.erp.vouchers.services.voucher_suggestion_service import voucher_suggestion_service


def _iso_date(value: str | None, field: str) -> str | None:
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{field} must be YYYY-MM-DD") from exc
    return text


def _like_query(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"

router = APIRouter()


@router.post("/vouchers")
def create_voucher(request: VoucherCreateRequest, context=Depends(require_voucher_admin)) -> dict:
    from app.modules.erp.security.branch_scope_sql import resolve_branch_id_for_write

    try:
        branch_id = resolve_branch_id_for_write(context.attrs, explicit_branch_id=request.branch_id)
        item = voucher_service.create(
            context.org_id,
            voucher_type=request.voucher_type,
            voucher_date=request.voucher_date,
            lines=[line.model_dump() for line in request.lines],
            narration=request.narration,
            company_id=request.company_id,
            branch_id=branch_id,
            reference_type=request.reference_type,
            reference_id=request.reference_id,
            created_by=context.user_id,
            idempotency_key=request.idempotency_key,
            metadata=request.metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.get("/vouchers")
def list_vouchers(
    context=Depends(require_voucher_read),
    voucher_type: str | None = Query(default=None),
    status: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict:
    from app.modules.erp.security.branch_scope_sql import branch_ids_from_attrs

    start = _iso_date(date_from, "date_from")
    end = _iso_date(date_to, "date_to")
    if start and end and start > end:
        raise HTTPException(status_code=400, detail="date_from must be on or before date_to")
    page = voucher_service.list(
        context.org_id,
        voucher_type=voucher_type,
        status=status,
        limit=limit,
        offset=offset,
        branch_ids=branch_ids_from_attrs(context.attrs),
        date_from=start,
        date_to=end,
        q=_like_query(q),
    )
    return {"request_id": context.request_id, **page}


@router.post("/vouchers/suggest")
def suggest_voucher_lines(request: VoucherSuggestRequest, context=Depends(require_voucher_read)) -> dict:
    party_id = (request.party_id or "").strip() or None
    if party_id:
        try:
            party_id = str(UUID(party_id))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="party_id must be a UUID") from exc
    suggestions = voucher_suggestion_service.suggest(
        context.org_id,
        voucher_type=request.voucher_type,
        narration=request.narration,
        party_type=request.party_type,
        party_id=party_id,
    )
    return {"request_id": context.request_id, "suggestions": suggestions}


@router.put("/vouchers/{voucher_id}")
def update_voucher_draft(
    voucher_id: str,
    request: VoucherUpdateRequest,
    context=Depends(require_voucher_admin),
) -> dict:
    try:
        if request.voucher_date is not None:
            _iso_date(request.voucher_date, "voucher_date")
        fields_set = request.model_fields_set
        item = voucher_service.update_draft(
            context.org_id,
            voucher_id=voucher_id,
            voucher_date=request.voucher_date,
            narration=request.narration,
            narration_set="narration" in fields_set,
            lines=[line.model_dump() for line in request.lines] if request.lines is not None else None,
            actor_id=context.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.get("/vouchers/{voucher_id}")
def get_voucher(voucher_id: str, context=Depends(require_voucher_read)) -> dict:
    try:
        item = voucher_service.get(context.org_id, voucher_id=voucher_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.post("/vouchers/{voucher_id}/validate")
def validate_voucher(voucher_id: str, context=Depends(require_voucher_admin)) -> dict:
    try:
        item = voucher_service.validate(context.org_id, voucher_id=voucher_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.post("/vouchers/{voucher_id}/submit")
def submit_voucher(voucher_id: str, context=Depends(require_voucher_admin)) -> dict:
    try:
        item = voucher_service.submit_for_approval(
            context.org_id, voucher_id=voucher_id, submitted_by=context.user_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.post("/vouchers/{voucher_id}/approve")
def approve_voucher(
    voucher_id: str,
    request: VoucherApproveRequest,
    context=Depends(require_voucher_admin),
) -> dict:
    try:
        item = voucher_service.approve(
            context.org_id,
            voucher_id=voucher_id,
            approver_id=context.user_id,
            auto_post=request.auto_post,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.post("/vouchers/{voucher_id}/generate-journal")
def generate_journal(voucher_id: str, context=Depends(require_voucher_admin)) -> dict:
    try:
        item = voucher_service.generate_journal(
            context.org_id, voucher_id=voucher_id, approver_id=context.user_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.post("/vouchers/{voucher_id}/post")
def post_voucher(voucher_id: str, context=Depends(require_voucher_admin)) -> dict:
    try:
        item = voucher_service.post(context.org_id, voucher_id=voucher_id, posted_by=context.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.post("/vouchers/{voucher_id}/cancel")
def cancel_voucher(voucher_id: str, context=Depends(require_voucher_admin)) -> dict:
    try:
        item = voucher_service.cancel(context.org_id, voucher_id=voucher_id, actor_id=context.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}


@router.post("/vouchers/{voucher_id}/reverse")
def reverse_voucher(voucher_id: str, context=Depends(require_voucher_admin)) -> dict:
    try:
        item = voucher_service.reverse(context.org_id, voucher_id=voucher_id, reversed_by=context.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "item": item}
