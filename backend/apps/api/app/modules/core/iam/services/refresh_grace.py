"""Short-lived cache so duplicate concurrent refresh requests succeed after rotation (SEC-05)."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any

from app.services.redis_client import get_redis_client

_GRACE_SECONDS = 30
_INFLIGHT_SECONDS = 30
_WAIT_SECONDS = 15.0
_POLL_SECONDS = 0.2
_PREFIX = "iam:refresh_grace"
_INFLIGHT_PREFIX = "iam:refresh_inflight"

# Process-local mirror: same-process duplicates resolve without Redis, and dev works without Redis.
_local_lock = threading.Lock()
_local: dict[str, tuple[float, str]] = {}


def _digest(raw_refresh_token: str) -> str:
    return hashlib.sha256(raw_refresh_token.encode("utf-8")).hexdigest()


def _key(raw_refresh_token: str) -> str:
    return f"{_PREFIX}:{_digest(raw_refresh_token)}"


def _inflight_key(raw_refresh_token: str) -> str:
    return f"{_INFLIGHT_PREFIX}:{_digest(raw_refresh_token)}"


def _local_set(key: str, value: str, ttl: float, *, nx: bool = False) -> bool:
    now = time.monotonic()
    with _local_lock:
        current = _local.get(key)
        if nx and current and current[0] > now:
            return False
        if len(_local) > 10_000:
            for k in [k for k, (exp, _) in _local.items() if exp <= now]:
                _local.pop(k, None)
        _local[key] = (now + ttl, value)
        return True


def _local_get(key: str) -> str | None:
    with _local_lock:
        current = _local.get(key)
        if not current:
            return None
        if current[0] <= time.monotonic():
            _local.pop(key, None)
            return None
        return current[1]


def _redis_get(key: str) -> str | None:
    client = get_redis_client()
    if client is None:
        return None
    try:
        value = client.get(key)
    except Exception:
        return None
    return str(value) if value else None


def store_grace_result(raw_refresh_token: str, result: dict[str, Any]) -> None:
    payload = json.dumps(result)
    _local_set(_key(raw_refresh_token), payload, _GRACE_SECONDS)
    client = get_redis_client()
    if client is None:
        return
    client.setex(_key(raw_refresh_token), _GRACE_SECONDS, payload)


def get_grace_result(raw_refresh_token: str) -> dict[str, Any] | None:
    key = _key(raw_refresh_token)
    stored = _local_get(key) or _redis_get(key)
    if not stored:
        return None
    try:
        return json.loads(stored)
    except json.JSONDecodeError:
        return None


def mark_inflight(raw_refresh_token: str) -> bool:
    """Record that a rotation for this token has started (before it is consumed).

    Returns True when this caller is the first to refresh the token within the window,
    False when another refresh of the same token is already underway.
    """
    key = _inflight_key(raw_refresh_token)
    first_local = _local_set(key, "1", _INFLIGHT_SECONDS, nx=True)
    client = get_redis_client()
    if client is None:
        return first_local
    try:
        return bool(client.set(key, "1", nx=True, ex=_INFLIGHT_SECONDS)) and first_local
    except Exception:
        return first_local


def is_inflight(raw_refresh_token: str) -> bool:
    key = _inflight_key(raw_refresh_token)
    return bool(_local_get(key) or _redis_get(key))


def wait_for_grace_result(raw_refresh_token: str, *, timeout: float = _WAIT_SECONDS) -> dict[str, Any] | None:
    """Wait for a concurrent rotation of the same token to publish its result."""
    deadline = time.monotonic() + timeout
    while True:
        grace = get_grace_result(raw_refresh_token)
        if grace:
            return grace
        if time.monotonic() >= deadline or not is_inflight(raw_refresh_token):
            return None
        time.sleep(_POLL_SECONDS)
