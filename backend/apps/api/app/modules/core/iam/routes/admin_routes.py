import logging
from datetime import date, datetime, time, timezone
from uuid import UUID

import psycopg

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import build_request_context
from app.modules.core.iam.repositories import organization_repo, permission_repo, role_repo, user_repo
from app.modules.core.iam.routes.idempotency_helper import check_idempotency, mark_idempotency
from app.modules.core.iam.middleware.mutation_guard import require_db_mutation
from app.modules.core.iam.middleware.permission_guard import require_permission
from app.modules.core.iam.validators.org_validator import validate_org_slug
from app.modules.core.iam.validators.permission_validator import validate_permission_key

logger = logging.getLogger(__name__)
router = APIRouter(tags=["iam-admin"])


def _require_admin(context) -> None:
    require_db_mutation(
        context,
        ["org.admin"],
        detail="org.admin permission required",
        allow_tenant_admin=True,
    )


class UpdateUserStatusRequest(BaseModel):
    status: str = Field(pattern="^(active|suspended|deactivated)$")
    idempotency_key: str | None = None


class CreateRoleRequest(BaseModel):
    name: str
    description: str | None = None
    policy_context: dict = Field(default_factory=dict)
    idempotency_key: str | None = None


class UpdateRoleRequest(BaseModel):
    description: str | None = None
    policy_context: dict | None = None


class RolePermissionRequest(BaseModel):
    permission_key: str


class CreateOrganizationRequest(BaseModel):
    name: str
    slug: str
    country_code: str = "IN"
    timezone: str = "Asia/Kolkata"
    currency: str = "INR"
    plan: str = "finance_starter"
    admin_email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    valid_until: date | None = None
    grace_days: int = Field(default=15, ge=0, le=365)
    max_users: int | None = Field(default=None, ge=1)
    idempotency_key: str | None = None


class LicenceRequest(BaseModel):
    plan_key: str | None = None
    valid_until: date | None = None  # None = no expiry
    grace_days: int = Field(default=15, ge=0, le=365)
    max_users: int | None = Field(default=None, ge=1)  # None = the plan's number


class AdminInviteRequest(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UpdateOrgRequest(BaseModel):
    name: str | None = None
    timezone: str | None = None
    currency: str | None = None


class UpdateCompanyRequest(BaseModel):
    legal_name: str | None = None
    gstin: str | None = None
    status: str | None = None


class UpdateBranchRequest(BaseModel):
    branch_name: str | None = None
    state_code: str | None = None


class CreateCompanyRequest(BaseModel):
    legal_name: str
    base_currency: str = "INR"
    financial_year_start: str = "04-01"
    gstin: str | None = None
    idempotency_key: str | None = None


class CreateBranchRequest(BaseModel):
    company_id: str
    branch_code: str
    branch_name: str
    state_code: str | None = None
    idempotency_key: str | None = None


class CreateBusinessUnitRequest(BaseModel):
    unit_code: str
    unit_name: str
    company_id: str | None = None
    idempotency_key: str | None = None


@router.patch("/users/{user_id}")
def update_user_status(user_id: str, body: UpdateUserStatusRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    check_idempotency("iam:user_status", context, body.idempotency_key)
    row = user_repo.update_status(context.org_id, user_id, body.status)
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    if body.status == "suspended":
        from app.modules.core.iam.repositories import session_repo

        session_repo.revoke_all_for_user(context.org_id, user_id)
    mark_idempotency("iam:user_status", context, body.idempotency_key)
    return {"request_id": context.request_id, "user": row, "verification_status": "iam_user_status_updated"}


@router.post("/admin/users/{user_id}/sessions/revoke-all")
def admin_revoke_all_sessions(user_id: str, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    from app.modules.core.iam.repositories import session_repo
    from app.modules.core.iam.services.auth_audit_service import record_auth_event

    count = session_repo.revoke_all_for_user(context.org_id, user_id)
    record_auth_event(
        event="admin_revoke_sessions",
        success=True,
        org_id=context.org_id,
        user_id=user_id,
        metadata={"revoked_count": count, "actor_id": context.user_id},
    )
    return {
        "request_id": context.request_id,
        "status": "revoked",
        "revoked_count": count,
        "verification_status": "iam_admin_sessions_revoked",
    }


@router.post("/roles")
def create_role(body: CreateRoleRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    check_idempotency("iam:role_create", context, body.idempotency_key)
    existing = role_repo.get_role_by_name(context.org_id, body.name)
    if existing:
        raise HTTPException(status_code=409, detail="Role already exists")
    row = role_repo.create_role(
        context.org_id,
        body.name,
        description=body.description,
        policy_context=body.policy_context,
    )
    mark_idempotency("iam:role_create", context, body.idempotency_key)
    return {"request_id": context.request_id, "role": row, "verification_status": "iam_role_created"}


@router.get("/roles/{role_id}")
def get_role(role_id: str, context=Depends(build_request_context)) -> dict:
    row = role_repo.get_role_by_id(context.org_id, role_id)
    if not row:
        raise HTTPException(status_code=404, detail="Role not found")
    return {
        "request_id": context.request_id,
        "id": row["id"],
        "org_id": row["org_id"],
        "name": row["name"],
        "description": row.get("description"),
        "system_role": bool(row.get("system_role")),
        "policy_context": row.get("policy_context") or {},
        "verification_status": "iam_role_fetched",
    }


@router.patch("/roles/{role_id}")
def update_role(role_id: str, body: UpdateRoleRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    row = role_repo.update_role(
        context.org_id,
        role_id,
        description=body.description,
        policy_context=body.policy_context,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Role not found")
    return {"request_id": context.request_id, "role": row, "verification_status": "iam_role_updated"}


@router.post("/roles/{role_id}/permissions")
def add_role_permission(role_id: str, body: RolePermissionRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    try:
        validate_permission_key(body.permission_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    perm = permission_repo.get_by_key(body.permission_key)
    if not perm:
        raise HTTPException(status_code=404, detail="Permission not found")
    role_repo.assign_permission(context.org_id, role_id, perm["id"])
    return {"request_id": context.request_id, "status": "assigned", "verification_status": "iam_role_permission_added"}


@router.delete("/roles/{role_id}/permissions/{permission_key}")
def remove_role_permission(role_id: str, permission_key: str, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    perm = permission_repo.get_by_key(permission_key)
    if not perm:
        raise HTTPException(status_code=404, detail="Permission not found")
    role_repo.remove_permission(context.org_id, role_id, perm["id"])
    return {"request_id": context.request_id, "status": "removed", "verification_status": "iam_role_permission_removed"}


@router.post("/organizations")
def create_organization(body: CreateOrganizationRequest, context=Depends(require_permission("platform.admin"))) -> dict:
    # Platform operators only: a customer admin cannot sign into another org (one home org per user),
    # so letting them create orgs only created billable, unreachable tenants.
    try:
        validate_org_slug(body.slug)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    from app.modules.platform.billing.services.plan_service import plan_service

    if not plan_service.get_plan(body.plan):
        # "starter" used to be the default here, which is not a billing plan, so new orgs got no subscription
        raise HTTPException(status_code=400, detail=f"Unknown plan: {body.plan}")
    check_idempotency("iam:org_create", context, body.idempotency_key)
    try:
        row = organization_repo.create_organization(
            body.name,
            body.slug,
            country_code=body.country_code,
            timezone=body.timezone,
            currency=body.currency,
            plan=body.plan,
            standard_roles=True,
        )
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="An organization with this slug already exists") from exc
    try:
        from app.modules.platform.billing.services.subscription_service import subscription_service

        subscription_service.bootstrap_org(str(row["id"]), plan_key=body.plan)
        _save_licence(str(row["id"]), body.valid_until, body.grace_days, body.max_users)
    except Exception:
        logger.warning("billing bootstrap failed for new org %s", row["id"], exc_info=True)
    invite = None
    if body.admin_email:
        from app.modules.core.iam.services.invite_service import create_invite

        # The token is returned once; the operator sends it to the customer's first admin.
        invite = create_invite(
            org_id=str(row["id"]),
            email=body.admin_email,
            role_name="tenant_admin",
            invited_by=context.user_id,
            trace_id=context.request_id,
        )
    mark_idempotency("iam:org_create", context, body.idempotency_key)
    return {
        "request_id": context.request_id,
        "organization": row,
        "admin_invite": invite,
        "verification_status": "iam_org_created",
    }


def _save_licence(org_id: str, valid_until: date | None, grace_days: int, max_users: int | None) -> dict | None:
    from app.modules.platform.billing.repositories.billing_repository import billing_repository

    # valid through the whole of that day, India time (23:59:59 IST = 18:29:59 UTC)
    until = datetime.combine(valid_until, time(18, 29, 59), tzinfo=timezone.utc) if valid_until else None
    return billing_repository.set_licence(org_id, valid_until=until, grace_days=grace_days, max_users=max_users)


@router.get("/platform/tenants")
def list_tenants(context=Depends(require_permission("platform.admin"))) -> dict:
    from app.modules.platform.billing.repositories.billing_repository import billing_repository
    from app.modules.platform.billing.services.licence_service import licence_state

    items = []
    for row in billing_repository.platform_tenants():
        state = licence_state(row)
        items.append({
            **{k: (str(v) if k.endswith("_id") and v else v) for k, v in row.items()},
            "licence_status": state["status"],
            "read_only_from": state["read_only_from"],
            "days_left": state["days_left"],
            "user_limit": row.get("max_users") or row.get("plan_max_users"),
        })
    return {"request_id": context.request_id, "items": items}


@router.put("/platform/tenants/{org_id}/licence")
def set_tenant_licence(org_id: UUID, body: LicenceRequest, context=Depends(require_permission("platform.admin"))) -> dict:
    from app.modules.platform.billing.services.licence_service import licence_service
    from app.modules.platform.billing.services.plan_service import plan_service
    from app.modules.platform.billing.services.subscription_service import subscription_service

    org_id = str(org_id)
    if body.plan_key:
        if not plan_service.get_plan(body.plan_key):
            raise HTTPException(status_code=400, detail=f"Unknown plan: {body.plan_key}")
        subscription_service.assign_plan(org_id, body.plan_key)
    elif not subscription_service.get_subscription(org_id):
        subscription_service.bootstrap_org(org_id)
    if _save_licence(org_id, body.valid_until, body.grace_days, body.max_users) is None:
        raise HTTPException(status_code=404, detail="Organisation not found")
    logger.info("licence set for org %s by %s", org_id, context.user_id)
    return {"request_id": context.request_id, "licence": licence_service.state(org_id)}


@router.post("/platform/tenants/{org_id}/admin-invite")
def invite_tenant_admin(org_id: UUID, body: AdminInviteRequest, context=Depends(require_permission("platform.admin"))) -> dict:
    from app.modules.core.iam.services.invite_service import create_invite

    try:
        invite = create_invite(
            org_id=str(org_id), email=body.email, role_name="tenant_admin",
            invited_by=context.user_id, trace_id=context.request_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request_id": context.request_id, "admin_invite": invite}


@router.post("/platform/tenants/{org_id}/invites/{invite_id}/resend")
def resend_tenant_invite(org_id: UUID, invite_id: UUID, context=Depends(require_permission("platform.admin"))) -> dict:
    from app.modules.core.iam.services.invite_service import resend_invite

    try:
        invite = resend_invite(org_id=str(org_id), invite_id=str(invite_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"request_id": context.request_id, "admin_invite": invite}


@router.patch("/organizations/current")
def update_current_org(body: UpdateOrgRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    row = organization_repo.update_organization(
        context.org_id,
        name=body.name,
        timezone=body.timezone,
        currency=body.currency,
    )
    return {"request_id": context.request_id, "organization": row, "verification_status": "iam_org_updated"}


@router.post("/organizations/companies")
def create_company(body: CreateCompanyRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    try:
        from app.modules.platform.billing.services.usage_service import usage_service

        usage_service.check_quota(context.org_id, "max_entities", increment=1)
    except Exception as exc:
        from app.modules.platform.billing.exceptions import BillingDenied
        from fastapi import HTTPException

        if isinstance(exc, BillingDenied):
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    check_idempotency("iam:company_create", context, body.idempotency_key)
    row = organization_repo.create_company(
        context.org_id,
        body.legal_name,
        base_currency=body.base_currency,
        financial_year_start=body.financial_year_start,
        gstin=body.gstin,
    )
    mark_idempotency("iam:company_create", context, body.idempotency_key)
    return {"request_id": context.request_id, "company": row, "verification_status": "iam_company_created"}


@router.patch("/organizations/companies/{company_id}")
def update_company(company_id: str, body: UpdateCompanyRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    row = organization_repo.update_company(
        context.org_id,
        company_id,
        legal_name=body.legal_name,
        gstin=body.gstin,
        status=body.status,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Company not found")
    return {"request_id": context.request_id, "company": row, "verification_status": "iam_company_updated"}


@router.post("/organizations/branches")
def create_branch(body: CreateBranchRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    check_idempotency("iam:branch_create", context, body.idempotency_key)
    row = organization_repo.create_branch(
        context.org_id,
        body.company_id,
        body.branch_code,
        body.branch_name,
        state_code=body.state_code,
    )
    mark_idempotency("iam:branch_create", context, body.idempotency_key)
    return {"request_id": context.request_id, "branch": row, "verification_status": "iam_branch_created"}


@router.patch("/organizations/branches/{branch_id}")
def update_branch(branch_id: str, body: UpdateBranchRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    row = organization_repo.update_branch(
        context.org_id,
        branch_id,
        branch_name=body.branch_name,
        state_code=body.state_code,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Branch not found")
    return {"request_id": context.request_id, "branch": row, "verification_status": "iam_branch_updated"}


@router.get("/organizations/business-units")
def list_business_units(context=Depends(build_request_context)) -> dict:
    rows = organization_repo.list_business_units(context.org_id)
    return {"request_id": context.request_id, "items": rows, "verification_status": "iam_business_units_listed"}


@router.post("/organizations/business-units")
def create_business_unit(body: CreateBusinessUnitRequest, context=Depends(build_request_context)) -> dict:
    _require_admin(context)
    check_idempotency("iam:bu_create", context, body.idempotency_key)
    row = organization_repo.create_business_unit(
        context.org_id,
        body.unit_code,
        body.unit_name,
        company_id=body.company_id,
    )
    mark_idempotency("iam:bu_create", context, body.idempotency_key)
    return {"request_id": context.request_id, "business_unit": row, "verification_status": "iam_business_unit_created"}


@router.get("/organizations/validate-slug/{slug}")
def validate_slug(slug: str, context=Depends(build_request_context)) -> dict:
    try:
        validate_org_slug(slug)
    except ValueError as exc:
        return {"request_id": context.request_id, "valid": False, "reason": str(exc)}
    return {"request_id": context.request_id, "valid": True, "verification_status": "slug_valid"}
