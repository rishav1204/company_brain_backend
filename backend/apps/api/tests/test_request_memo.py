"""Org controls are read once per request, never across requests, and re-read after a write."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.platform.control_plane.repositories.control_plane_repository import control_plane_repository
from app.services.request_memo import RequestMemoMiddleware, remember


def test_org_controls_read_once_per_request_and_fresh_next_request(monkeypatch) -> None:
    reads: list[str] = []
    monkeypatch.setattr(control_plane_repository, "_read_org_controls", lambda org: reads.append(org) or {"org_id": org, "ai_enabled": len(reads) == 1})
    app = FastAPI()

    @app.get("/x")
    def x():
        return [control_plane_repository.get_org_controls("o1")["ai_enabled"] for _ in range(6)]

    app.add_middleware(RequestMemoMiddleware)
    client = TestClient(app)
    assert client.get("/x").json() == [True] * 6 and reads == ["o1"]
    assert client.get("/x").json() == [False] * 6 and reads == ["o1", "o1"]  # new request, fresh read


def test_outside_a_request_nothing_is_remembered() -> None:
    calls: list[int] = []
    remember("k", lambda: calls.append(1))
    remember("k", lambda: calls.append(1))
    assert calls == [1, 1]
