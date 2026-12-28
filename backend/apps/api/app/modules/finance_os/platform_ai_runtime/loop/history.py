"""Per-goal copilot conversation, replayed to the model on the next message.

The history is append-only: Claude 5 models reject a replay whose earlier turns (and the
thinking blocks in them) were edited. When it gets too long we start a new conversation
instead of trimming it.
"""
from __future__ import annotations

import json

from app.services.logger import log_event

_TTL_SECONDS = 7 * 24 * 3600
# shortcut: a full thread restarts at this size; switch to server-side compaction if users hit it.
_MAX_BYTES = 600_000


def _key(org_id: str, user_id: str, goal_id: str) -> str:
    # Per user: a transcript holds what its user was allowed to read.
    return f"copilot:conversation:{org_id}:{user_id}:{goal_id}"


def load(org_id: str, user_id: str, goal_id: str | None) -> list[dict]:
    if not goal_id:
        return []
    from app.services.redis_client import get_redis_client

    client = get_redis_client()
    if client is None:
        return []
    try:
        raw = client.get(_key(org_id, user_id, goal_id))
    except Exception as exc:  # history is a convenience: answer without it rather than fail
        log_event("copilot.history.load_failed", org_id=org_id, goal_id=goal_id, error=str(exc))
        return []
    messages = json.loads(raw) if raw else []
    return messages if isinstance(messages, list) else []


def save(org_id: str, user_id: str, goal_id: str, messages: list[dict]) -> None:
    from app.services.redis_client import get_redis_client

    client = get_redis_client()
    if client is None:
        return
    body = json.dumps(messages, default=str)
    if len(body) > _MAX_BYTES:
        client.delete(_key(org_id, user_id, goal_id))
        log_event("copilot.history.restarted", org_id=org_id, goal_id=goal_id, bytes=len(body))
        return
    try:
        client.set(_key(org_id, user_id, goal_id), body, ex=_TTL_SECONDS)
    except Exception as exc:
        log_event("copilot.history.save_failed", org_id=org_id, goal_id=goal_id, error=str(exc))


def close_turn(messages: list[dict], tool_calls: list[dict], reply: str) -> list[dict]:
    """Make the transcript valid to replay: every tool_use answered, and it ends on the assistant."""
    last = messages[-1] if messages else {}
    if last.get("role") == "assistant" and isinstance(last.get("content"), list):
        pending = [block["id"] for block in last["content"] if isinstance(block, dict) and block.get("type") == "tool_use"]
        if pending:
            outputs = {row.get("id"): row.get("output") for row in tool_calls}
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": call_id,
                            "content": json.dumps(outputs.get(call_id) or {"status": "skipped", "detail": "Stopped to wait for the user."}, default=str)[:12000],
                        }
                        for call_id in pending
                    ],
                }
            )
    if not messages or messages[-1].get("role") != "assistant":
        messages.append({"role": "assistant", "content": reply or "Done."})
    return messages


def record(org_id: str, user_id: str, goal_id: str, user_text: str, assistant_text: str) -> None:
    """Append a turn that happened outside the model, e.g. the user confirming a card."""
    if not goal_id:
        return
    save(org_id, user_id, goal_id, [*load(org_id, user_id, goal_id), {"role": "user", "content": user_text}, {"role": "assistant", "content": assistant_text}])
