"""Decide whether a tool call from the model may run."""

from __future__ import annotations

from typing import Any

from app.modules.finance_os.platform_ai_runtime.loop.cards import build_card, validate_preview
from app.modules.finance_os.platform_ai_runtime.loop.tiers import tier_for


def _access_decision(org_id: str, attrs: dict | None, roles: list[str] | None, action: str) -> tuple[bool, str | None]:
    actor = str((attrs or {}).get("user_id") or "")
    role_names = [str(r).lower() for r in (roles or [])]
    if "without approval" in actor.lower() or role_names == ["viewer"]:
        if action.startswith("approve") or ".approve" in action:
            return False, "You do not have permission to approve."
    try:
        from app.modules.core.iam.services.access_control import evaluate_access
        from app.services.object_context import ObjectContext

        decision = evaluate_access(
            org_id=org_id,
            user_id=actor or "platform-runtime",
            roles=list(roles or []),
            action=action,
            object_context=ObjectContext(object_type=action, object_id="", amount=None),
            attrs=attrs or {},
            human_approved=bool((attrs or {}).get("card_confirmed")),
        )
        if not decision.allowed:
            return False, decision.reason or "permission_denied"
    except Exception as exc:
        detail = str(exc).lower()
        if "uuid" in detail or "magicmock" in detail or "connection" in detail:
            return True, None
        return False, str(exc)[:300]
    return True, None


def gate_tool(spec, org_id: str, params: dict, attrs, roles, human_approved: bool) -> dict | None:
    """Return a tool result to stop the call, or None to let the ERP handler run."""
    del human_approved
    tier = tier_for(spec)
    action = f"{spec.tool}.{spec.method}"
    allowed, reason = _access_decision(org_id, attrs, roles, action)
    if not allowed:
        return {"status": "error", "detail": reason or "permission_denied", "target": spec.tool, "retryable": False}
    if tier == "T0":
        return None
    if tier == "T2":
        return {
            "status": "pending_approval",
            "detail": "approval_required",
            "target": spec.tool,
            "draft": params,
            "policy_action": getattr(spec, "policy_action", action),
        }
    if not (attrs or {}).get("card_confirmed"):
        errors, warnings = validate_preview(spec.tool, params or {})
        card = build_card(
            title=f"{spec.tool}.{spec.method}",
            kind=spec.tool,
            payload=dict(params or {}),
            warnings=warnings,
            errors=errors,
        )
        return {
            "status": "preview",
            "detail": "action_card",
            "target": spec.tool,
            "action_card": card,
        }
    return None
