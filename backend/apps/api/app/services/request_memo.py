"""Values read once per HTTP request and reused only inside that request.

Nothing outlives the request, so nothing can go stale across requests; this only stops one request
from re-reading the same row several times (each read is several round trips to the database).
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable

_memo: ContextVar[dict | None] = ContextVar("request_memo", default=None)


def remember(key: str, load: Callable[[], Any]) -> Any:
    memo = _memo.get()
    if memo is None:  # outside a request (workers, scripts): no memo
        return load()
    if key not in memo:
        memo[key] = load()
    return memo[key]


def forget(key: str) -> None:
    memo = _memo.get()
    if memo is not None:
        memo.pop(key, None)


def forget_prefix(prefix: str) -> None:
    memo = _memo.get()
    if memo is not None:
        for key in [k for k in memo if k.startswith(prefix)]:
            memo.pop(key, None)


@contextmanager
def memo_scope():
    """Give a background job the same once-per-run memo an HTTP request gets."""
    token = _memo.set({})
    try:
        yield
    finally:
        _memo.reset(token)


class RequestMemoMiddleware:
    """Outermost ASGI middleware: a fresh memo for each HTTP request."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = _memo.set({})
        try:
            await self.app(scope, receive, send)
        finally:
            _memo.reset(token)
