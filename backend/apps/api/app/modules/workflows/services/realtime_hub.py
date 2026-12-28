from __future__ import annotations

import json
import threading
from collections import defaultdict, deque
from typing import Any

from app.services.redis_client import get_redis_client

_MAX_EVENTS_PER_ORG = 500
_REDIS_CHANNEL_PREFIX = "workflow:events:"


class WorkflowRealtimeHub:
    """Recent events per org, each numbered (_seq) from a per-org counter.

    A cursor is the last _seq a reader has seen. It used to be a position in the trimmed list, which stopped
    moving once the list was full (no new events were delivered) and let every new stream replay the backlog.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, deque[dict[str, Any]]] = defaultdict(lambda: deque(maxlen=_MAX_EVENTS_PER_ORG))
        self._seq: dict[str, int] = defaultdict(int)
        self._redis = get_redis_client()

    def publish(self, org_id: str, event: dict[str, Any]) -> None:
        if self._redis:
            try:
                seq = int(self._redis.incr(f"{_REDIS_CHANNEL_PREFIX}{org_id}:seq"))
                numbered = {**event, "_seq": seq}
                self._redis.publish(f"{_REDIS_CHANNEL_PREFIX}{org_id}", json.dumps(numbered))
                self._redis.lpush(f"{_REDIS_CHANNEL_PREFIX}{org_id}:log", json.dumps(numbered))
                self._redis.ltrim(f"{_REDIS_CHANNEL_PREFIX}{org_id}:log", 0, _MAX_EVENTS_PER_ORG - 1)
                return
            except Exception:
                pass
        with self._lock:
            self._seq[org_id] += 1
            self._events[org_id].append({**event, "_seq": self._seq[org_id]})

    def latest(self, org_id: str) -> int:
        """The cursor of the newest event: a stream that starts here gets only what happens from now on."""
        if self._redis:
            try:
                return int(self._redis.get(f"{_REDIS_CHANNEL_PREFIX}{org_id}:seq") or 0)
            except Exception:
                pass
        with self._lock:
            return self._seq[org_id]

    def since(self, org_id: str, cursor: int = 0) -> tuple[list[dict[str, Any]], int]:
        items: list[dict[str, Any]] | None = None
        if self._redis:
            try:
                raw = self._redis.lrange(f"{_REDIS_CHANNEL_PREFIX}{org_id}:log", 0, _MAX_EVENTS_PER_ORG - 1)
                items = [json.loads(x) for x in reversed(raw)]
            except Exception:
                items = None
        if items is None:
            with self._lock:
                items = list(self._events.get(org_id, []))
        chunk = [e for e in items if int(e.get("_seq") or 0) > cursor]
        return chunk, max([cursor] + [int(e.get("_seq") or 0) for e in chunk])


workflow_realtime_hub = WorkflowRealtimeHub()
