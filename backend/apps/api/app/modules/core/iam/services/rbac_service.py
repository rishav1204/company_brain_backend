import logging

from app.modules.core.iam.repositories import permission_repo, role_repo

logger = logging.getLogger(__name__)


PRIVILEGED_ROLE_NAMES = frozenset({"tenant_admin", "system_admin", "org.admin"})


def is_privileged_role(role_name: str) -> bool:
    return str(role_name or "").lower() in PRIVILEGED_ROLE_NAMES


def assert_can_assign_role(org_id: str, actor_user_id: str, target_role_name: str) -> None:
    if not is_privileged_role(target_role_name):
        return
    if has_permission(org_id, actor_user_id, "system.admin"):
        return
    db_roles = {r.lower() for r in list_role_names(org_id, actor_user_id)}
    if "tenant_admin" in db_roles:
        return
    raise PermissionError(f"Insufficient privilege to assign role: {target_role_name}")


def list_role_names(org_id: str, user_id: str) -> list[str]:
    rows = role_repo.list_user_roles(org_id, user_id)
    return [str(row["role_name"]) for row in rows if row.get("role_name")]


def has_permission(org_id: str, user_id: str, permission_key: str) -> bool:
    if not permission_key:
        return True
    try:
        permissions = permission_repo.list_permissions_for_user(org_id, user_id)
        return permission_key in permissions
    except Exception as exc:
        logger.warning("iam_permission_lookup_failed org_id=%s user_id=%s error=%s", org_id, user_id, exc)
        return False


def merge_policy_context_from_rows(rows: list[dict]) -> dict:
    """Merge ABAC policy_context from preloaded role rows."""
    merged: dict = {}
    max_amounts: list[float] = []
    disallowed: set[str] = set()
    for row in rows:
        ctx = row.get("policy_context") or {}
        if not isinstance(ctx, dict):
            continue
        if ctx.get("read_only"):
            merged["read_only"] = True
        if ctx.get("mfa_required"):
            merged["mfa_required"] = True
        max_val = ctx.get("max_approve_amount")
        if max_val is not None:
            try:
                max_amounts.append(float(max_val))
            except (TypeError, ValueError):
                pass
        for action in ctx.get("disallowed_actions", []) or []:
            disallowed.add(str(action))
    has_unlimited = any((row.get("policy_context") or {}).get("max_approve_amount") is None for row in rows)
    if not has_unlimited and max_amounts:
        merged["max_approve_amount"] = max(max_amounts)
    if disallowed:
        merged["disallowed_actions"] = sorted(disallowed)

    branch_ids: list[str] = []
    company_ids: list[str] = []
    has_unscoped_assignment = False
    for row in rows:
        branch_id = row.get("branch_id")
        company_id = row.get("company_id")
        if branch_id:
            branch_ids.append(str(branch_id))
        if company_id:
            company_ids.append(str(company_id))
        if not branch_id and not company_id:
            has_unscoped_assignment = True
    if branch_ids and not has_unscoped_assignment:
        merged["allowed_branch_ids"] = sorted(set(branch_ids))
    if company_ids and not has_unscoped_assignment:
        merged["allowed_company_ids"] = sorted(set(company_ids))

    department_ids: list[str] = []
    has_unscoped_dept = False
    for row in rows:
        dept_id = row.get("department_id")
        if dept_id:
            department_ids.append(str(dept_id))
        elif not row.get("branch_id") and not row.get("company_id"):
            has_unscoped_dept = True
    if department_ids and not has_unscoped_dept:
        merged["allowed_department_ids"] = sorted(set(department_ids))

    merged_rules: list[dict] = []
    for row in rows:
        ctx = row.get("policy_context") or {}
        if not isinstance(ctx, dict):
            continue
        rules = ctx.get("rules")
        if isinstance(rules, list):
            merged_rules.extend([r for r in rules if isinstance(r, dict)])
    if merged_rules:
        merged["rules"] = merged_rules
    return merged


def merge_policy_context(org_id: str, user_id: str) -> dict:
    """Merge ABAC policy_context from all assigned roles into JWT attrs."""
    rows = role_repo.list_user_roles(org_id, user_id)
    return merge_policy_context_from_rows(rows)


def permission_key_for_action(action: str, object_type: str = "") -> str:
    action_permission_map = {
        "approve_payment": "payment.approve",
        "post_journal": "journal.post",
        "release_filing": "gst.file",
    }
    if action in action_permission_map:
        return action_permission_map[action]
    object_action_permission_map = {
        ("workflow", "approve"): "approval.decide",
        ("workflow", "reject"): "approval.decide",
    }
    if (object_type, action) in object_action_permission_map:
        return object_action_permission_map[(object_type, action)]
    if object_type and action:
        candidate = f"{object_type}.{action}"
        if candidate.count(".") == 1:
            return candidate
    return ""


def can_access_sensitive_field(
    org_id: str,
    user_id: str,
    roles: list[str],
    field_name: str,
) -> bool:
    from app.services.policy_service import can_access_field

    field_permission_map = {
        "bank_account_number": "field.bank",
        "tax_id": "field.tax",
        "salary": "field.payroll",
        "ssn": "field.pii",
    }
    perm = field_permission_map.get(field_name)
    if perm:
        try:
            from app.modules.core.iam.services.auth_service import iam_db_enabled

            if iam_db_enabled() and not has_permission(org_id, user_id, perm):
                return False
        except Exception:
            pass
    return can_access_field(roles, field_name)
