"""Credit question shortcut and the usage object on a copilot reply."""

from __future__ import annotations

import re

from app.modules.finance_os.platform_ai_runtime.schemas.runtime_schema import (
    CopilotChatResponse,
    CopilotUsage,
    PlanMetadata,
)
from app.modules.platform.billing.billing_hooks import set_turn_charge, waive_ai_charge
from app.modules.platform.billing.constants import TASK_CLASS_CREDITS

_CREDIT_QUESTION = re.compile(
    r"how many credits|credits do i have|credits left|credit balance|my credits|credits remaining",
    re.I,
)

_NO_CHARGE = {"failed", "blocked", "blocked_by_firewall", "rate_limited", "security_blocked"}


def is_credit_balance_question(message: str) -> bool:
    return bool(_CREDIT_QUESTION.search(message or ""))


def credits_for_class(task_class: str) -> float:
    return float(TASK_CLASS_CREDITS.get(task_class or "read", TASK_CLASS_CREDITS["read"]))


def charge_for_response(response: CopilotChatResponse) -> float:
    """Credits this turn should deduct. Zero when the turn failed or only asked a question."""
    status = (response.status or "").lower()
    mode = (response.mode or "").lower()
    if status in _NO_CHARGE or mode in _NO_CHARGE or mode == "credit_balance":
        return 0.0
    if response.ask_user and not response.action_card:
        return 0.0
    task_class = "read"
    if response.usage and response.usage.task_class:
        task_class = response.usage.task_class
    if task_class in {"clarify", "safety"}:
        return 0.0
    return credits_for_class(task_class)


def apply_turn_charge(response: CopilotChatResponse) -> float:
    amount = charge_for_response(response)
    if amount <= 0:
        waive_ai_charge()
        return 0.0
    key = response.goal_id if response.goal_id and response.goal_id not in {"", "native"} else None
    set_turn_charge(amount, idempotency_key=key)
    return amount


def _balance(org_id: str) -> float | None:
    try:
        from app.modules.platform.billing.services.credit_service import credit_service

        return float(credit_service.get_balance(org_id))
    except Exception:
        return None


def attach_usage(response: CopilotChatResponse, org_id: str, *, credits_used: float) -> CopilotChatResponse:
    task_class = "read"
    if response.usage and response.usage.task_class:
        task_class = response.usage.task_class
    elif response.mode == "credit_balance":
        task_class = "clarify"
    response.usage = CopilotUsage(
        task_class=task_class,
        credits_used=float(credits_used),
        balance_after=_balance(org_id),
    )
    return response


def credit_balance_response(org_id: str, *, goal_id: str | None = None) -> CopilotChatResponse:
    balance = _balance(org_id)
    shown = "unknown" if balance is None else f"{balance:g}"
    return CopilotChatResponse(
        goal_id=goal_id or "",
        goal_run_id="",
        status="completed",
        assistant_message=f"You have {shown} credits left. This answer did not use the model.",
        mode="credit_balance",
        plan=PlanMetadata(reasoning="billing balance, no model call", confidence=1.0, risk_level="low"),
        approval_required=False,
        progress_percent=1.0,
        usage=CopilotUsage(task_class="clarify", credits_used=0, balance_after=balance),
    )
