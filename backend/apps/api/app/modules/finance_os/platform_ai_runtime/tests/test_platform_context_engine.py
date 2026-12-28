from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.modules.finance_os.platform_ai_runtime.context.entity_resolver import entity_resolver
from app.modules.finance_os.platform_ai_runtime.context.intent_engine import intent_engine
from app.modules.finance_os.platform_ai_runtime.context.context_planner import context_planner
from app.modules.finance_os.platform_ai_runtime.context.context_compressor import context_compressor
from app.modules.finance_os.platform_ai_runtime.context.schemas.context_schema import (
    ConversationState,
    IntentResult,
    PlatformContext,
    ResolvedEntity,
)
from app.modules.finance_os.platform_ai_runtime.schemas.runtime_schema import WorldState, WorldStateScreen


import pytest





def test_intent_gst_read_question() -> None:
    result = intent_engine.classify("How much GST did we pay last quarter?", use_llm=False)
    assert result.intent in {"read", "analysis"}
    assert "gst" in result.suggested_modules or result.intent == "analysis"


def test_intent_create_po_action() -> None:
    result = intent_engine.classify("Create a purchase order for 10 laptops", use_llm=False)
    assert result.intent == "action"


def test_intent_mixed_then_action() -> None:
    result = intent_engine.classify("Show overdue invoices then pay them", use_llm=False)
    assert result.intent == "mixed"


def test_entity_resolver_screen_context() -> None:
    ws = WorldState(screen=WorldStateScreen(module="M11_AP", entity_type="invoice", entity_id="inv-123"))
    entities = entity_resolver.resolve("Why is this pending?", world_state=ws)
    assert any(e.entity_type == "invoice" and e.entity_id == "inv-123" for e in entities)


def test_entity_resolver_period_keyword() -> None:
    entities = entity_resolver.resolve("How much GST last quarter?", world_state=WorldState())
    assert any(e.entity_type == "period" for e in entities)


def test_context_planner_gst_sources() -> None:
    intent = IntentResult(intent="read", confidence=0.9, suggested_modules=["gst"])
    entities = [ResolvedEntity(entity_type="gst", source="nlp_keyword")]
    plan = context_planner.plan(intent=intent, entities=entities, world_state=WorldState(), message="GST paid?")
    source_types = {s.source_type for s in plan.sources}
    assert "erp" in source_types or "bridge" in source_types
    assert "memory" in source_types


def test_context_compressor_token_budget() -> None:
    ctx = PlatformContext(
        intent=IntentResult(intent="read"),
        world_state=WorldState(),
        memory=[{"content": "x" * 500, "title": "GST note"} for _ in range(10)],
        erp_facts={"gst": {"total": 1000, "items": [{"id": i} for i in range(20)]}},
        summaries={},
    )
    compressed = context_compressor.compress(ctx, token_budget=500)
    assert compressed.token_estimate <= 500
    assert compressed.summaries




@patch("app.modules.finance_os.platform_ai_runtime.context.retrieval_orchestrator.retrieval_orchestrator.fetch")
@patch("app.modules.finance_os.platform_ai_runtime.context.working_memory.working_memory.load")
def test_platform_context_engine_build(mock_wm_load, mock_fetch) -> None:
    from app.modules.finance_os.platform_ai_runtime.context.platform_context_engine import platform_context_engine

    mock_wm_load.return_value = ConversationState()
    mock_fetch.return_value = {
        "memory": [{"content": "Vendor X bills monthly", "final_score": 0.9}],
        "graph": [],
        "erp_facts": {"ap": {"total_outstanding": 42}},
        "documents": [],
        "policies": [],
        "retrieval_trace": [{"source": "memory", "ok": True}],
    }
    ctx = platform_context_engine.build(
        "11111111-1111-4111-8111-111111111111",
        message="Which vendors are paid late?",
        world_state=WorldState(screen=WorldStateScreen(module="M11_AP")),
        user_id="user-1",
    )
    assert ctx.summaries
    assert ctx.intent.intent in {"read", "analysis"}


