"""Organisation licences: valid-until date, grace period, then read-only. Set by the platform operator."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException

from app.modules.platform.billing.repositories.billing_repository import billing_repository

_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# Writes that stay allowed while read-only: signing in and out, renewing, and POST routes that only read.
# shortcut: a path list, not per-route flags; a new POST route that only reads must be added here to work when read-only.
_READ_ONLY_ALLOWED = (
    "/auth/",
    "/billing",
    "/licence",
    "/copilot/chat",
    "/copilot/ask",
    "/query/",
    "/export",
    "/calculate",
    "/simulate",
    "/challan-validate",
    "/identity/resolve",
)


def licence_state(sub: dict[str, Any] | None, now: datetime | None = None) -> dict[str, Any]:
    """active / grace / read_only from a subscription row. No valid_until means no expiry."""
    now = now or datetime.now(timezone.utc)
    valid_until = (sub or {}).get("valid_until")
    grace = (sub or {}).get("grace_days")
    grace_days = 15 if grace is None else int(grace)  # 0 is a real choice: read-only the day after expiry
    if not valid_until:
        return {"status": "active", "valid_until": None, "read_only_from": None, "days_left": None, "grace_days": grace_days}
    read_only_from = valid_until + timedelta(days=grace_days)
    if now < valid_until:
        status, until = "active", valid_until
    elif now < read_only_from:
        status, until = "grace", read_only_from
    else:
        status, until = "read_only", None
    return {
        "status": status,
        "valid_until": valid_until.isoformat(),
        "read_only_from": read_only_from.isoformat(),
        "days_left": (until - now).days if until else 0,
        "grace_days": grace_days,
    }


class LicenceService:
    def state(self, org_id: str) -> dict[str, Any]:
        try:
            sub = billing_repository.get_org_subscription(org_id)
        except Exception:
            sub = None  # billing schema missing: never lock an org out because of it
        out = licence_state(sub)
        out["plan_key"] = (sub or {}).get("plan_key")
        out["max_users"] = (sub or {}).get("max_users")
        return out

    def gate(self, method: str, path: str, org_id: str | None) -> None:
        """Refuse writes for a read-only org. Called once per request from build_request_context."""
        if method.upper() not in _WRITE_METHODS or not org_id or any(p in path for p in _READ_ONLY_ALLOWED):
            return
        state = self.state(org_id)
        if state["status"] == "read_only":
            raise HTTPException(
                status_code=402,
                detail=f"The licence ended on {state['valid_until'][:10]}. The account is read-only until it is renewed.",
            )


licence_service = LicenceService()
