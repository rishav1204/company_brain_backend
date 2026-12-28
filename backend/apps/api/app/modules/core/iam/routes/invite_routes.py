from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import build_request_context
from app.modules.core.iam.routes.idempotency_helper import check_idempotency, mark_idempotency
from app.modules.core.iam.middleware.mutation_guard import require_db_mutation
from app.modules.core.iam.services.api_key_auth_service import scope_allows
from app.modules.core.iam.services.invite_service import accept_invite, create_invite
from pydantic import BaseModel, Field


class InviteRequest(BaseModel):
    email: str
    role_name: str
    company_id: str | None = None
    branch_id: str | None = None
    idempotency_key: str | None = None


class AcceptInviteRequest(BaseModel):
    invite_token: str
    password: str
    display_name: str


router = APIRouter(tags=["iam-invites"])


def _require_user_manage(context) -> None:
    if context.auth_method == "api_key":
        scopes = context.api_key_scopes or context.permissions or []
        if not scope_allows(scopes, "user.manage"):
            raise HTTPException(status_code=403, detail="API key missing scope: user.manage")
        return
    require_db_mutation(
        context,
        ["user.manage"],
        detail="user.manage permission required",
        allow_tenant_admin=True,
    )


@router.post("/users/invites")
def invite_user(body: InviteRequest, context=Depends(build_request_context)) -> dict:
    _require_user_manage(context)
    check_idempotency("iam:invite", context, body.idempotency_key)
    try:
        result = create_invite(
            org_id=context.org_id,
            email=body.email,
            role_name=body.role_name,
            invited_by=context.user_id,
            trace_id=context.request_id,
            company_id=body.company_id,
            branch_id=body.branch_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mark_idempotency("iam:invite", context, body.idempotency_key)
    return {
        "request_id": context.request_id,
        **result,
        "confidence": 0.99,
        "verification_status": "user_invited",
    }


@router.get("/users/invites")
def list_pending_invites(context=Depends(build_request_context)) -> dict:
    _require_user_manage(context)
    from app.services.db import get_db_conn, set_rls_org

    with get_db_conn() as conn:
        set_rls_org(conn, context.org_id)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT i.id::text AS id, i.email, r.name AS role_name, i.expires_at, i.created_at,
                       i.expires_at < now() AS expired
                FROM core.user_invites i LEFT JOIN core.roles r ON r.id = i.role_id
                WHERE i.org_id = %s::uuid AND i.status = 'pending'
                ORDER BY i.created_at DESC LIMIT 200
                """,
                (context.org_id,),
            )
            items = [dict(r) for r in cur.fetchall()]
    return {"request_id": context.request_id, "items": items}


@router.post("/users/invites/{invite_id}/resend")
def resend_user_invite(invite_id: UUID, context=Depends(build_request_context)) -> dict:
    _require_user_manage(context)
    from app.modules.core.iam.services.invite_service import resend_invite

    try:
        result = resend_invite(org_id=context.org_id, invite_id=str(invite_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"request_id": context.request_id, **result, "verification_status": "invite_resent"}


@router.get("/licence")
def current_licence(context=Depends(build_request_context)) -> dict:
    """The signed-in org's licence, for the renewal banner."""
    from app.modules.platform.billing.services.licence_service import licence_service
    from app.modules.platform.billing.services.usage_service import usage_service

    return {
        "request_id": context.request_id,
        **licence_service.state(context.org_id),
        "users": usage_service.current_usage(context.org_id, "users"),
        "user_limit": usage_service.get_limit(context.org_id, "max_users"),
    }


@router.post("/auth/invite/accept")
def accept_user_invite(body: AcceptInviteRequest) -> dict:
    trace_id = str(uuid4())  # events store trace ids as uuid; there is no request context before sign-in
    try:
        user = accept_invite(
            invite_token=body.invite_token,
            password=body.password,
            display_name=body.display_name,
            trace_id=trace_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "request_id": trace_id,
        "user_id": user["id"],
        "email": user["email"],
        "org_id": user["org_id"],
        "confidence": 0.99,
        "verification_status": "invite_accepted",
    }
