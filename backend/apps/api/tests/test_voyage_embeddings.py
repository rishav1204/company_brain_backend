"""Voyage embeddings: request shape, response parsing, and readiness."""
from __future__ import annotations

import httpx

from app.core.config import settings
from app.services import llm_provider as lp


def test_voyage_request_and_response(monkeypatch):
    seen = {}

    def fake_post(url, headers, json, timeout):
        seen.update(url=url, auth=headers["Authorization"], body=json)
        return httpx.Response(
            200,
            json={"object": "list", "data": [{"embedding": [0.5] * 1024, "index": 0}], "usage": {"total_tokens": 7}},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(settings, "voyage_api_key", "k", raising=False)
    monkeypatch.setattr(settings, "embedding_dimensions", 1024, raising=False)
    vector, tokens = lp._voyage_embedding("cash in bank", model="voyage-4")
    assert seen["url"] == "https://api.voyageai.com/v1/embeddings"
    assert seen["auth"] == "Bearer k"
    assert seen["body"] == {"input": ["cash in bank"], "model": "voyage-4", "output_dimension": 1024}
    assert len(vector) == 1024 and tokens == 7


def test_voyage_ready_needs_its_own_key(monkeypatch):
    monkeypatch.setattr(settings, "embedding_provider", "voyage", raising=False)
    monkeypatch.setattr(settings, "voyage_api_key", "", raising=False)
    assert lp.llm_provider.embedding_ready() is False
    monkeypatch.setattr(settings, "voyage_api_key", "k", raising=False)
    assert lp.llm_provider.embedding_ready() is True
