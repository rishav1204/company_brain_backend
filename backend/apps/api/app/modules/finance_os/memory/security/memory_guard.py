from __future__ import annotations

from fastapi import HTTPException


READ_ROLES = {"tenant_admin", "finance_manager", "controller", "cfo", "auditor"}
WRITE_ROLES = {"tenant_admin", "finance_admin", "controller", "cfo"}


from app.modules.platform.billing.security.billing_enforce import enforce_billing


def require_memory_read(user: dict) -> None:
    enforce_billing(user.get("org_id"), "memory")
    perms = set(user.get("permissions") or [])
    roles = set(user.get("roles") or [])
    if "memory.read" in perms or "finance_os.read" in perms:
        return
    if roles.intersection(READ_ROLES):
        return
    raise HTTPException(status_code=403, detail="memory.read permission required")


def require_memory_write(user: dict) -> None:
    enforce_billing(user.get("org_id"), "memory")
    perms = set(user.get("permissions") or [])
    roles = set(user.get("roles") or [])
    if "memory.write" in perms or "finance_admin" in perms or "finance_os.write" in perms:
        return
    if roles.intersection(WRITE_ROLES):
        return
    raise HTTPException(status_code=403, detail="memory.write permission required")
