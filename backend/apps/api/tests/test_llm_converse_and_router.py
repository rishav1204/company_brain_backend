"""Week 1: converse sends native blocks to Anthropic; the router never resolves a retired Claude id."""

from __future__ import annotations

from types import SimpleNamespace

from app.core.config import settings
from app.services.ai_gateway.model_router import model_router
from app.services.llm_provider import llm_provider


class _Block(SimpleNamespace):
    def model_dump(self, **_):
        return {k: v for k, v in vars(self).items() if v is not None}


class _FakeMessages:
    def __init__(self, response):
        self.response = response
        self.kwargs: dict = {}

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def _fake_client(response):
    plain = _FakeMessages(response)
    beta = _FakeMessages(response)
    return SimpleNamespace(messages=plain, beta=SimpleNamespace(messages=beta)), plain, beta


def _response(stop_reason="tool_use"):
    return SimpleNamespace(
        content=[
            _Block(type="text", text="Looking."),
            _Block(type="tool_use", id="toolu_1", name="ap__list_invoices", input={"status": "approved"}),
        ],
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0),
    )


def _setup(monkeypatch, response, strong="claude-opus-5-6"):
    client, plain, beta = _fake_client(response)
    monkeypatch.setattr(llm_provider, "anthropic_client", client)
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(settings, "anthropic_model_strong", strong)
    return plain, beta


def test_converse_round_trips_tool_blocks(monkeypatch) -> None:
    plain, beta = _setup(monkeypatch, _response())
    history = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "approved bills?"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t0", "name": "ap.get_invoice", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t0", "content": "{}"}]},
    ]
    out = llm_provider.converse(history, [{"name": "ap.list_invoices", "description": "x"}])
    sent = beta.kwargs  # Opus 5.x goes through the beta endpoint for server-side fallbacks
    assert sent["fallbacks"] == "default"
    assert "temperature" not in sent
    assert sent["output_config"] == {"effort": "medium"}
    assert sent["tools"][0]["name"] == "ap__list_invoices"
    assert sent["messages"][1]["content"][0]["name"] == "ap__get_invoice"
    assert sent["messages"][2]["content"][0]["type"] == "tool_result"
    assert out["tool_calls"] == [{"name": "ap.list_invoices", "id": "toolu_1", "input": {"status": "approved"}}]
    assert out["content"][1]["type"] == "tool_use"
    assert out["stop_reason"] == "tool_use"
    assert plain.kwargs == {}


def test_tool_calls_dropped_unless_model_stopped_for_them(monkeypatch) -> None:
    _setup(monkeypatch, _response(stop_reason="max_tokens"))
    out = llm_provider.converse([{"role": "user", "content": "hi"}], [])
    assert out["tool_calls"] == [] and out["stop_reason"] == "max_tokens"


def test_haiku_has_no_server_fallback(monkeypatch) -> None:
    plain, beta = _setup(monkeypatch, _response(), strong="claude-haiku-5-5")
    llm_provider.converse([{"role": "user", "content": "hi"}], [])
    assert plain.kwargs["model"] == "claude-haiku-5-5" and beta.kwargs == {}


def test_retired_claude_ids_in_env_fall_back_to_current(monkeypatch) -> None:
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    for name in ("anthropic_model", "ai_chat_model", "anthropic_model_cheap", "anthropic_model_strong"):
        monkeypatch.setattr(settings, name, "claude-3-5-haiku-latest")
    aliases = model_router.aliases()
    assert aliases["standard"] == "claude-opus-5-6"
    assert aliases["strong"] == "claude-opus-5-6"
    assert aliases["cheap"] == "claude-haiku-5-5"


def test_configured_current_id_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "anthropic_model_strong", "claude-opus-5-5")
    assert model_router.aliases()["strong"] == "claude-opus-5-5"


def test_price_table_matches_current_list_prices() -> None:
    assert model_router.unit_prices("claude-haiku-5-5") == {"input": 0.10, "output": 0.50}
    assert model_router.unit_prices("claude-opus-5-6") == {"input": 4.0, "output": 20.0}


def test_single_shot_claude5_call_has_no_temperature_and_room_to_think(monkeypatch) -> None:
    plain, _ = _setup(monkeypatch, SimpleNamespace(content=[_Block(type="text", text="ok")], usage=None, model="claude-opus-5-6"))
    llm_provider._invoke_anthropic("claude-opus-5-6", [{"role": "user", "content": "hi"}], 0.2, 256)
    assert "temperature" not in plain.kwargs
    assert plain.kwargs["max_tokens"] == 4096 and plain.kwargs["output_config"] == {"effort": "low"}


def test_deferred_and_server_tools_pass_through(monkeypatch) -> None:
    _, beta = _setup(monkeypatch, _response())
    tools = [
        {"name": "entity_search", "description": "x", "input_schema": {"type": "object", "properties": {}}},
        {"type": "tool_search_tool_bm25_20251119", "name": "tool_search_tool_bm25"},
        {"name": "ap.create_invoice", "description": "y", "input_schema": {"type": "object", "properties": {}}, "defer_loading": True},
    ]
    llm_provider.converse([{"role": "user", "content": "hi"}], tools)
    sent = beta.kwargs["tools"]
    assert sent[1] == {"type": "tool_search_tool_bm25_20251119", "name": "tool_search_tool_bm25"}
    assert sent[2]["name"] == "ap__create_invoice" and sent[2]["defer_loading"] is True
    assert "defer_loading" not in sent[0]


class _FakeStream:
    def __init__(self, response, deltas):
        self.response, self.text_stream = response, iter(deltas)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.response


def test_on_text_streams_deltas_and_returns_the_final_message(monkeypatch) -> None:
    _, beta = _setup(monkeypatch, _response(stop_reason="end_turn"))
    sent = {}

    def stream(**kwargs):
        sent.update(kwargs)
        return _FakeStream(_response(stop_reason="end_turn"), ["Look", "ing."])

    beta.stream = stream
    deltas: list[str] = []
    out = llm_provider.converse([{"role": "user", "content": "hi"}], [], on_text=deltas.append)
    assert deltas == ["Look", "ing."]
    assert out["text"] == "Looking." and out["stop_reason"] == "end_turn"
    assert sent["fallbacks"] == "default" and beta.kwargs == {}  # streamed, create() never called
