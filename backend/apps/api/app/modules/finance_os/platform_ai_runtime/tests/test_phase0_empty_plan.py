from app.modules.finance_os.platform_ai_runtime.context.schemas.context_schema import (
    IntentResult,
    PlatformContext,
)
from app.modules.finance_os.platform_ai_runtime.engine.goal_planner import _catalog_hint, _heuristic_plan
from app.modules.finance_os.platform_ai_runtime.schemas.runtime_schema import WorldState


def test_create_ap_without_details_is_not_a_completed_empty_plan() -> None:
    ctx = PlatformContext(
        intent=IntentResult(intent="action"),
        world_state=WorldState(),
        summaries={"memory": "preloaded"},
    )
    graph, meta = _heuristic_plan(
        "Can you create an AP for me?",
        WorldState(),
        platform_context=ctx,
        skip_retrieval_steps=True,
    )
    assert graph.nodes == {}
    assert "did not create" in (meta.collaboration_message or "").lower()
    assert "no retrieval" not in meta.reasoning.lower()


def test_planner_prompt_lists_real_ap_tool() -> None:
    hint = _catalog_hint("create an AP invoice for Acme")
    assert "ap.create_invoice" in hint
    assert "ap.list_invoices" in hint
