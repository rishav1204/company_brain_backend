from __future__ import annotations

from app.modules.workflows.services import realtime_hub as mod


def _hub(monkeypatch):
    monkeypatch.setattr(mod, "get_redis_client", lambda: None)
    return mod.WorkflowRealtimeHub()


def test_new_stream_starts_after_the_backlog(monkeypatch) -> None:
    hub = _hub(monkeypatch)
    for i in range(3):
        hub.publish("org", {"n": i})
    cursor = hub.latest("org")
    assert hub.since("org", cursor) == ([], cursor)  # nothing replayed on connect
    hub.publish("org", {"n": 3})
    events, cursor = hub.since("org", cursor)
    assert [e["n"] for e in events] == [3]


def test_events_keep_flowing_after_the_log_is_full(monkeypatch) -> None:
    hub = _hub(monkeypatch)
    for i in range(mod._MAX_EVENTS_PER_ORG + 5):
        hub.publish("org", {"n": i})
    cursor = hub.latest("org")
    hub.publish("org", {"n": "new"})
    events, _ = hub.since("org", cursor)
    assert [e["n"] for e in events] == ["new"]  # a list-position cursor stalled here
    assert hub.since("other-org", 0) == ([], 0)
