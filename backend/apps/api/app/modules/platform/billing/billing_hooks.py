from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from app.core.config import settings
from app.modules.platform.billing.services.billing_guard import BillingCheckRequest, billing_guard
from app.modules.platform.billing.services.credit_service import credit_service
from app.modules.platform.billing.exceptions import BillingDenied, InsufficientCredits, QuotaExceeded
from app.services.logger import log_event

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.I,
)


_suppress_charge: ContextVar[bool] = ContextVar("billing_suppress_charge", default=False)
_turn_charge: ContextVar[float | None] = ContextVar("billing_turn_charge", default=None)
_turn_idempotency: ContextVar[str | None] = ContextVar("billing_turn_idempotency", default=None)


def waive_ai_charge() -> None:
    """Do not deduct credits for this turn (firewall block, failure, or no tool ran)."""
    _suppress_charge.set(True)


def set_turn_charge(amount: float, *, idempotency_key: str | None = None) -> None:
    """Charge this task class once. The same goal id does not deduct again."""
    _turn_charge.set(float(amount))
    if idempotency_key:
        _turn_idempotency.set(idempotency_key)


def _billing_org_ready(org_id: object) -> bool:
    if not isinstance(org_id, str):
        return False
    return bool(_UUID_RE.match(org_id.strip()))


@contextmanager
def billing_ai_operation(
    org_id: str,
    *,
    feature: str,
    operation_code: str,
    credit_amount: float | None = None,
    skip_credits: bool = False,
) -> Iterator[None]:
    charge_flag = _suppress_charge.set(False)
    amount_flag = _turn_charge.set(None)
    idem_flag = _turn_idempotency.set(None)
    try:
        if not _billing_org_ready(org_id):
            yield
            return
        try:
            billing_guard.check(
                BillingCheckRequest(
                    org_id=org_id,
                    feature=feature,
                    operation_code=operation_code,
                    credit_amount=credit_amount,
                    skip_credits=skip_credits,
                )
            )
        except (BillingDenied, InsufficientCredits, QuotaExceeded):
            raise
        except Exception as exc:
            log_event(
                "billing.guard.failed",
                org_id=org_id,
                feature=feature,
                operation_code=operation_code,
                detail=str(exc),
            )
            if not settings.billing_fail_open_ai:
                raise
        try:
            yield
        except Exception:
            raise
        else:
            if not skip_credits and not _suppress_charge.get() and _billing_org_ready(org_id):
                amount = _turn_charge.get()
                if amount is None:
                    amount = credit_amount
                idem = _turn_idempotency.get()
                reference_id = idem if idem and _UUID_RE.match(idem) else None
                credit_service.commit_deduction(
                    org_id,
                    operation_code,
                    amount=amount,
                    idempotency_key=idem,
                    reference_type="copilot_goal" if reference_id else None,
                    reference_id=reference_id,
                )
    finally:
        _suppress_charge.reset(charge_flag)
        _turn_charge.reset(amount_flag)
        _turn_idempotency.reset(idem_flag)


def gate_ai_event(org_id: str, *, feature: str, operation_code: str) -> bool:
    """Returns False when billing denies (caller should skip pipeline)."""
    if not _billing_org_ready(org_id):
        return True
    try:
        billing_guard.check(
            BillingCheckRequest(
                org_id=org_id,
                feature=feature,
                operation_code=operation_code,
                skip_credits=True,
            )
        )
        return True
    except (BillingDenied, InsufficientCredits, QuotaExceeded):
        return False
    except Exception as exc:
        log_event("billing.gate_ai_event.failed", org_id=org_id, feature=feature, operation_code=operation_code, detail=str(exc))
        if not settings.billing_fail_open_ai:
            raise
        return False
