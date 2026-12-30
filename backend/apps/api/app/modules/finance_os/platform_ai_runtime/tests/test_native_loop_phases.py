"""Phase 0 runner plus the loop, cards, classes, and extraction checks."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from app.modules.finance_os.platform_ai_runtime.context.intent_engine import intent_engine
from app.modules.finance_os.platform_ai_runtime.loop.cards import plan_hash, validate_preview
from app.modules.finance_os.platform_ai_runtime.loop.native_loop import ScriptedModel, run_native_loop, select_tool_schemas
from app.modules.finance_os.platform_ai_runtime.loop.semantic import SandboxStore
from app.modules.finance_os.platform_ai_runtime.loop.tiers import tier_for
from app.modules.finance_os.platform_ai_runtime.loop.usage import credits_for_class
from app.modules.finance_os.platform_ai_runtime.tools.tool_spec import ToolSpec


def _runner():
    path = Path(__file__).resolve().parents[7] / "eval" / "run_copilot_phase0.py"
    spec = importlib.util.spec_from_file_location("run_copilot_phase0", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_phase0_runner_passes_all_cases() -> None:
    report = _runner().run_cases()
    assert report["passed"] == report["cases"] == 30
    assert report["safety_failures"] == 0
    assert report["false_completed"] == 0


def test_keyword_read_still_skips_the_model_when_loop_is_off() -> None:
    result = intent_engine.classify("What is the pending approval for?", use_llm=False)
    assert result.intent == "read"
    assert result.confidence >= 0.75


def test_tool_list_is_stable_with_catalog_deferred_behind_search() -> None:
    first = select_tool_schemas("create an AP invoice for Acme")
    assert first == select_tool_schemas("what is the cash position?")  # same prefix every turn: cacheable
    loaded = [item["name"] for item in first if not item.get("defer_loading")]
    assert {"resolve_party", "ask_user", "entity_search", "tool_search_tool_bm25"} <= set(loaded)
    deferred = [item for item in first if item.get("defer_loading")]
    assert len(deferred) >= 170
    invoice = next(item for item in deferred if item["name"] == "ap.create_invoice")
    assert invoice["input_schema"]["properties"]["invoice_amount"] == {"type": "number"}
    assert "vendor_id" in invoice["input_schema"]["required"]


def test_plan_hash_rejects_a_changed_payload() -> None:
    payload = {"invoice_amount": 100000, "gst_amount": 18000, "total_amount": 118000}
    first = plan_hash({"kind": "ap_invoice", "fields": payload, "lines": []})
    changed = dict(payload)
    changed["total_amount"] = 1
    assert plan_hash({"kind": "ap_invoice", "fields": changed, "lines": []}) != first


def test_confirm_is_idempotent_and_verifies() -> None:
    from app.modules.finance_os.platform_ai_runtime.loop.native_loop import confirm_card

    store = SandboxStore()
    payload = {"vendor_id": "v-acme-mum", "total_amount": 118000, "invoice_amount": 100000, "gst_amount": 18000}
    digest = plan_hash({"kind": "ap_invoice", "fields": payload, "lines": []})
    first = confirm_card(store, plan_hash_value=digest, payload=payload, kind="ap_invoice", idempotency_key="goal:1")
    second = confirm_card(store, plan_hash_value=digest, payload=payload, kind="ap_invoice", idempotency_key="goal:1")
    assert first["verified"] is True
    assert first["draft"]["id"] == second["draft"]["id"]
    assert len(store.data["draft"]) == 1


def test_post_is_a_commit_tier() -> None:
    spec = ToolSpec(tool="journals", method="post", module="m", service="s", fn="f", read_only=False)
    assert tier_for(spec) == "T2"
    read = ToolSpec(tool="ap", method="list_invoices", module="m", service="s", fn="f", read_only=True)
    assert tier_for(read) == "T0"


def test_class_prices() -> None:
    assert credits_for_class("read") == 1
    assert credits_for_class("draft") == 3
    assert credits_for_class("extraction") == 5
    assert credits_for_class("multi_step") == 8


def test_journal_validator_blocks_unbalanced_lines() -> None:
    errors, _warnings = validate_preview(
        "journal",
        {"lines": [{"debit_amount": 10, "credit_amount": 0}, {"debit_amount": 0, "credit_amount": 4}]},
    )
    assert errors


def test_reread_rejects_a_different_total() -> None:
    from app.modules.finance_os.platform_ai_runtime.loop.cards import records_match

    saved = {"invoice": {"vendor_id": "v-acme-mum", "invoice_number": "ACME-1", "total_amount": 1}}
    payload = {"vendor_id": "v-acme-mum", "invoice_number": "ACME-1", "total_amount": 118000}
    assert records_match(saved, payload) is False


def test_confirm_stamps_ai_origin_without_changing_other_fields() -> None:
    from app.modules.finance_os.platform_ai_runtime.loop.verify import stamp_ai_origin

    stamped = stamp_ai_origin(
        "ap",
        "create_invoice",
        {"vendor_id": "v-acme-mum", "total_amount": 118000},
        {"goal_id": "goal-1"},
    )
    assert stamped["vendor_id"] == "v-acme-mum"
    assert stamped["metadata"]["created_by_ai"] is True
    assert stamped["metadata"]["conversation_id"] == "goal-1"


def test_pending_query_uses_the_two_pending_statuses() -> None:
    from app.modules.finance_os.platform_ai_runtime.loop.semantic import statuses_for_query

    assert statuses_for_query("pending") == ["pending_review", "pending_approval"]
    assert statuses_for_query("pending approval") == ["pending_approval"]
    assert statuses_for_query("Acme Traders") is None


def test_repeated_read_answers_with_the_count() -> None:
    from app.modules.finance_os.platform_ai_runtime.loop.native_loop import ScriptedModel

    class Repeat(ScriptedModel):
        def converse(self, messages, tools, *, tier="strong"):
            del messages, tools, tier
            self.calls += 1
            return {
                "tool_calls": [
                    {"name": "entity_search", "id": f"c{self.calls}", "input": {"entity": "ap_invoice", "query": "approved"}}
                ],
                "text": "",
                "tokens": 10,
            }

    outcome = run_native_loop(
        "How many pending AP we have",
        org_id="11111111-1111-4111-8111-111111111111",
        model=Repeat(),
        sandbox=SandboxStore(),
    )
    assert outcome.status == "completed"
    assert outcome.task_class == "read"
    assert "2" in outcome.message


def test_shadow_read_returns_the_row_the_keyword_path_drops() -> None:
    outcome = run_native_loop(
        "What is the pending approval for?",
        org_id="11111111-1111-4111-8111-111111111111",
        model=ScriptedModel(),
        sandbox=SandboxStore(),
    )
    assert "apr-1" in outcome.message
    assert "Rita" in outcome.message


def test_plan_hash_survives_browser_json_round_trip() -> None:
    # Regression: a card hashed with 5000.0 came back from the browser as 5000 and was refused.
    from app.modules.finance_os.platform_ai_runtime.loop.cards import plan_hash

    sent = {"kind": "ar", "fields": {"subtotal": 5000.0, "gst_amount": 900.5, "lines": [{"amount": 1.0}]}, "lines": []}
    back = {"kind": "ar", "fields": {"subtotal": 5000, "gst_amount": 900.5, "lines": [{"amount": 1}]}, "lines": []}
    assert plan_hash(sent) == plan_hash(back)
    assert plan_hash(sent) != plan_hash({**back, "fields": {**back["fields"], "gst_amount": 900}})
