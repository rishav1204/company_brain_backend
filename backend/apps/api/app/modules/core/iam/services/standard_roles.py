"""The standard roles every organisation starts with, and what each may do.

Used by org provisioning and by the seed scripts, so a new customer org gets the same least-privilege
grants the demo and test tenants are checked against. platform.admin is never granted here.
"""
from __future__ import annotations

import json

# (name, description, policy_context)
STANDARD_ROLES: list[tuple[str, str, dict]] = [
    ("tenant_admin", "Full tenant administrator", {"max_approve_amount": None}),
    ("cfo", "Chief Financial Officer", {"max_approve_amount": None, "mfa_required": True}),
    ("controller", "Financial controller", {"max_approve_amount": None}),
    ("ap_manager", "Accounts payable manager", {"max_approve_amount": 1000000}),
    ("ap_executive", "Accounts payable executive", {"max_approve_amount": 500000}),
    ("ap_preparer", "AP preparer", {"max_approve_amount": 0, "disallowed_actions": ["approve_payment"]}),
    ("ar_manager", "Accounts receivable manager", {}),
    ("auditor", "Read-only auditor", {"read_only": True}),
    ("analyst", "Finance analyst", {"max_approve_amount": 0}),
    ("governance_admin", "Governance and payroll access", {}),
]

# SQL predicates over core.permissions p. Roles not listed (ap_preparer, governance_admin) start with no grants.
_READ_ALL = "p.action = 'read'"
ROLE_PERMISSION_RULES: dict[str, str] = {
    "tenant_admin": "p.permission_key <> 'platform.admin'",
    "cfo": "p.permission_key NOT IN ('platform.admin', 'ops.queue.manage', 'ops.worker.manage')",
    "controller": "p.permission_key NOT IN ('platform.admin', 'ops.queue.manage', 'ops.worker.manage', 'org.admin')",
    "analyst": _READ_ALL,
    "auditor": _READ_ALL,
    "ap_manager": f"({_READ_ALL} AND p.resource <> 'platform') OR p.permission_key IN ("
    "'invoice.create', 'invoice.approve', 'payment.create', 'payment.approve', 'approval.decide', "
    "'procurement.match', 'procurement.approve', 'expense.approve', 'task.assign')",
    "ap_executive": "p.permission_key IN ('invoice.read', 'invoice.create', 'payment.read', 'payment.create', "
    "'approval.read', 'bank.read', 'journal.read', 'procurement.read', 'procurement.receive', 'procurement.match', "
    "'expense.read', 'expense.create', 'task.read', 'organization.read', 'fiscal.read')",
    "ar_manager": f"({_READ_ALL} AND p.resource <> 'platform') OR p.permission_key IN ("
    "'invoice.create', 'invoice.approve', 'bank.reconcile', 'approval.decide', 'task.assign')",
}


def create_standard_roles(cur, org_id: str, role_ids: dict[str, str] | None = None) -> None:
    """Insert the standard roles (re-runnable). role_ids pins ids, as the seed scripts need; else new ids."""
    for name, description, policy in STANDARD_ROLES:
        role_id = (role_ids or {}).get(name)
        cur.execute(
            """
            INSERT INTO core.roles (id, org_id, name, description, system_role, policy_context)
            SELECT COALESCE(%s::uuid, gen_random_uuid()), %s::uuid, %s, %s, true, %s::jsonb
            WHERE NOT EXISTS (SELECT 1 FROM core.roles WHERE org_id = %s::uuid AND name = %s)
            """,
            (role_id, org_id, name, description, json.dumps(policy), org_id, name),
        )
        cur.execute(
            "UPDATE core.roles SET description = %s, policy_context = %s::jsonb WHERE org_id = %s::uuid AND name = %s",
            (description, json.dumps(policy), org_id, name),
        )


def apply_role_permissions(cur, org_id: str) -> None:
    """Replace the standard roles' grants with ROLE_PERMISSION_RULES (re-runnable; removes over-grants)."""
    for role, rule in ROLE_PERMISSION_RULES.items():
        cur.execute(
            "DELETE FROM core.role_permissions rp USING core.roles r "
            "WHERE rp.role_id = r.id AND r.org_id = %s::uuid AND r.name = %s",
            (org_id, role),
        )
        cur.execute(
            "INSERT INTO core.role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM core.roles r CROSS JOIN core.permissions p "
            f"WHERE r.org_id = %s::uuid AND r.name = %s AND ({rule}) ON CONFLICT DO NOTHING",
            (org_id, role),
        )


def grant_new_permissions(cur) -> int:
    """After migrations: give permissions that no role holds anywhere yet (just added by a migration) to the
    standard roles whose rule matches, in every org. Add-only: grants admins removed are not put back, because
    a permission some role still holds is not new."""
    cur.execute("SELECT to_regclass('core.role_permissions') IS NOT NULL AND to_regclass('core.roles') IS NOT NULL")
    if not _first(cur.fetchone()):
        return 0
    cur.execute(
        "SELECT p.id FROM core.permissions p "
        "WHERE NOT EXISTS (SELECT 1 FROM core.role_permissions rp WHERE rp.permission_id = p.id)"
    )
    new_ids = [_first(row) for row in cur.fetchall()]
    if not new_ids:
        return 0
    granted = 0
    for role, rule in ROLE_PERMISSION_RULES.items():
        cur.execute(
            "INSERT INTO core.role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM core.roles r JOIN core.permissions p ON p.id = ANY(%s) "
            f"WHERE r.name = %s AND ({rule}) ON CONFLICT DO NOTHING",
            (new_ids, role),
        )
        granted += cur.rowcount
    return granted


def _first(row):
    """First column of a tuple row (migration runner) or a dict row (app connections)."""
    if row is None:
        return None
    return next(iter(row.values())) if isinstance(row, dict) else row[0]
