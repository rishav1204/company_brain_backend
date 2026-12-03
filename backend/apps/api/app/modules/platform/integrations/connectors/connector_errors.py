from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def _stub_mode() -> bool:
    from app.core.config import settings

    return settings.integrations_use_stubs()


def fail_closed_in_prod(exc: Exception, *, operation: str) -> None:
    """Live connector mode must not continue after an HTTP or timeout failure."""
    if _stub_mode():
        return
    raise RuntimeError(f"Connector operation failed in production mode: {operation}") from exc


def stub_or_fail(stub_call: Callable[[], T], *, operation: str, exc: Exception | None = None) -> T:
    """Use the stub only when INTEGRATIONS_MODE=stub (or dev auto). Otherwise raise."""
    if _stub_mode():
        return stub_call()
    if exc is not None:
        raise RuntimeError(f"Connector operation failed in production mode: {operation}") from exc
    raise RuntimeError(
        f"Connector {operation} is not configured and stub fallback is disabled"
    )
