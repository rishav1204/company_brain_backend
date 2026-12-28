"""Week 1: the loop keeps native tool_use / tool_result history, handles stop reasons, and checks read access."""

from __future__ import annotations

from app.modules.finance_os.platform_ai_runtime.loop import native_loop
from app.modules.finance_os.platform_ai_runtime.loop.native_loop import _result_block, run_native_loop
from app.modules.finance_os.platform_ai_runtime.loop.semantic import SandboxStore

ORG = "11111111-1111-4111-8111-111111111111"


class Recording:
    """Calls one read, then answers. Keeps every messages list it was sent."""

    def __init__(self) -> None:
        self.seen: list[list[dict]] = []

    def converse(self, messages, tools, *, tier="strong"):
        del tools, tier
        self.seen.append([dict(m) for m in messages])
        if len(self.seen) == 1:
            block = {"type": "tool_use", "id": "toolu_1", "name": "entity_search", "input": {"entity": "vendor", "query": "acme"}}
            return {"text": "", "tool_calls": [{"name": "entity_search", "id": "toolu_1", "input": block["input"]}], "content": [block], "stop_reason": "tool_use", "tokens": 10}
        return {"text": "Acme Traders.", "tool_calls": [], "content": [], "stop_reason": "end_turn", "tokens": 10}


def test_second_turn_sees_its_tool_use_and_the_matching_result() -> None:
    model = Recording()
    outcome = run_native_loop("Show vendor acme", org_id=ORG, model=model, sandbox=SandboxStore())
    assert outcome.status == "completed"
    second = model.seen[1]
    assistant = second[-2]
    user = second[-1]
    assert assistant["role"] == "assistant" and assistant["content"][0]["type"] == "tool_use"
    assert user["role"] == "user"
    result = user["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_1"


def test_parallel_calls_return_all_results_in_one_user_turn() -> None:
    class Parallel(Recording):
        def converse(self, messages, tools, *, tier="strong"):
            if not self.seen:
                self.seen.append(messages)
                calls = [
                    {"name": "entity_search", "id": "a", "input": {"entity": "vendor", "query": "acme"}},
                    {"name": "entity_search", "id": "b", "input": {"entity": "customer", "query": "beta"}},
                ]
                return {"text": "", "tool_calls": calls, "stop_reason": "tool_use", "tokens": 10}
            self.seen.append([dict(m) for m in messages])
            return {"text": "done", "tool_calls": [], "stop_reason": "end_turn", "tokens": 10}

    model = Parallel()
    run_native_loop("vendors and customers", org_id=ORG, model=model, sandbox=SandboxStore())
    last = model.seen[1][-1]
    assert [block["tool_use_id"] for block in last["content"]] == ["a", "b"]


def test_refusal_is_a_failed_turn_with_no_tool_run() -> None:
    class Refuses:
        def converse(self, messages, tools, *, tier="strong"):
            return {"text": "", "tool_calls": [], "stop_reason": "refusal", "tokens": 5}

    outcome = run_native_loop("Show vendor acme", org_id=ORG, model=Refuses(), sandbox=SandboxStore())
    assert outcome.status == "failed" and outcome.tool_calls == []


def test_cut_off_reply_pauses_instead_of_claiming_done() -> None:
    class CutOff:
        def converse(self, messages, tools, *, tier="strong"):
            return {"text": "Half an ans", "tool_calls": [], "stop_reason": "max_tokens", "tokens": 5}

    outcome = run_native_loop("Show vendor acme", org_id=ORG, model=CutOff(), sandbox=SandboxStore())
    assert outcome.status == "paused"


def test_large_result_drops_rows_and_stays_valid_json() -> None:
    import json

    rows = [{"id": str(i), "name": "x" * 200} for i in range(500)]
    block = _result_block("t1", {"status": "ok", "items": rows, "total": 500})
    body = json.loads(block["content"])
    assert len(block["content"]) <= 12000
    assert body["truncated"] is True and body["total"] == 500 and len(body["items"]) < 500


def test_error_result_is_flagged() -> None:
    assert _result_block("t1", {"status": "error", "detail": "nope"})["is_error"] is True


def test_unknown_entity_read_is_denied() -> None:
    assert native_loop._read_denied("payroll_run", org_id=ORG, user_id="u1", roles=[], attrs=None)


def test_account_read_needs_no_extra_permission() -> None:
    assert native_loop._read_denied("account", org_id=ORG, user_id="u1", roles=[], attrs=None) is None


def test_live_read_uses_the_route_guard(monkeypatch) -> None:
    from fastapi import HTTPException

    from app.modules.erp.accounts_payable.security import ap_guard

    def deny(context):
        raise HTTPException(status_code=403, detail="AP read permission required")

    monkeypatch.setattr(ap_guard, "require_ap_read", deny)
    out = native_loop._live_call("entity_search", {"entity": "ap_invoice"}, ORG, "u1", [], None, None, "c1", set(), "")
    assert out["status"] == "error" and "permission" in out["detail"]


def test_access_check_error_fails_closed(monkeypatch) -> None:
    from app.modules.core.iam.services import access_control
    from app.modules.finance_os.platform_ai_runtime.loop.execution_gate import _access_decision

    def broken(**_):
        raise ConnectionError("connection refused")

    monkeypatch.setattr(access_control, "evaluate_access", broken)
    allowed, reason = _access_decision(ORG, {"user_id": "u1"}, ["tenant_admin"], "ap.create_invoice")
    assert allowed is False and "unavailable" in reason


def test_commit_metadata_makes_a_t2_even_with_a_new_method_name() -> None:
    from types import SimpleNamespace

    from app.modules.finance_os.platform_ai_runtime.loop.tiers import tier_for

    assert tier_for(SimpleNamespace(read_only=False, method="release_funds", mutation_type="execute", rollback_policy="")) == "T2"
    assert tier_for(SimpleNamespace(read_only=False, method="settle", mutation_type="update", rollback_policy="irreversible")) == "T2"
    assert tier_for(SimpleNamespace(read_only=False, method="create_po", mutation_type="create", rollback_policy="compensate")) == "T1"


def test_generated_schemas_cover_the_whole_catalog() -> None:
    """Regenerate with backend/scripts/gen_tool_schemas.py when this fails."""
    from app.modules.finance_os.platform_ai_runtime.tools.catalog import ALL_SPECS

    names = {f"{spec.tool}.{spec.method}" for spec in ALL_SPECS}
    assert names == set(native_loop._generated_schemas())


class _Registry:
    def __init__(self, rows):
        self.rows = rows

    def search(self, org_id, *, entity, query=None, limit=20):
        return {"status": "ok", "items": self.rows.get(entity, []), "total": len(self.rows.get(entity, []))}

    def citation(self, entity, row):
        return {"entity_type": entity, "entity_id": row["id"], "label": row.get("name", ""), "path": f"/x/{row['id']}"}

    def names(self):
        return ["vendor"]


def _live(monkeypatch, rows):
    from app.modules.finance_os.platform_ai_runtime.loop import semantic

    registry = _Registry(rows)
    monkeypatch.setattr(semantic, "semantic_registry", registry)
    monkeypatch.setattr(semantic, "register_live_entities", lambda: None)
    monkeypatch.setattr(native_loop, "_read_denied", lambda *a, **k: None)
    return registry


def test_live_resolve_party_asks_on_a_tie(monkeypatch) -> None:
    _live(monkeypatch, {"vendor": [{"id": "v1", "name": "Acme Mumbai"}, {"id": "v2", "name": "Acme Pune"}]})
    out = native_loop._live_call("resolve_party", {"name": "acme", "kind": "vendor"}, ORG, "u1", [], None, None, "c1", set(), "")
    assert out["status"] == "needs_input" and len(out["ask_user"]["options"]) == 2


def test_live_reads_record_ids_so_drafts_can_use_them(monkeypatch) -> None:
    _live(monkeypatch, {"vendor": [{"id": "v1", "name": "Acme Traders"}]})
    seen: set[str] = set()
    out = native_loop._live_call("resolve_party", {"name": "acme", "kind": "vendor"}, ORG, "u1", [], None, None, "c1", seen, "")
    assert out["items"][0]["id"] == "v1" and "v1" in seen
    assert out["citations"][0]["entity_id"] == "v1"


class _FakeRedis:
    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key] = value

    def delete(self, key):
        self.data.pop(key, None)


class _Echo:
    """Answers in text and remembers what it was sent."""

    def __init__(self):
        self.seen: list[list[dict]] = []

    def converse(self, messages, tools, *, tier="strong"):
        self.seen.append(list(messages))
        return {"text": f"reply {len(self.seen)}", "tool_calls": [], "content": [{"type": "text", "text": f"reply {len(self.seen)}"}], "stop_reason": "end_turn", "tokens": 5}


def _redis(monkeypatch):
    import app.services.redis_client as redis_client

    fake = _FakeRedis()
    monkeypatch.setattr(redis_client, "get_redis_client", lambda: fake)
    return fake


def test_goal_conversation_is_replayed_on_the_next_message(monkeypatch) -> None:
    _redis(monkeypatch)
    model = _Echo()
    first = run_native_loop("Which vendors are overdue?", org_id=ORG, model=model)
    assert first.goal_id
    run_native_loop("And the second one?", org_id=ORG, model=model, goal_id=first.goal_id)
    replay = model.seen[1]
    assert [m["role"] for m in replay] == ["system", "user", "assistant", "user"]
    assert replay[1]["content"] == "Which vendors are overdue?"
    assert replay[2]["content"] == [{"type": "text", "text": "reply 1"}]  # stored exactly as the API returned it


def test_sandbox_runs_keep_no_history(monkeypatch) -> None:
    fake = _redis(monkeypatch)
    run_native_loop("Show vendor acme", org_id=ORG, model=Recording(), sandbox=SandboxStore())
    assert fake.data == {}


def test_stopping_mid_batch_leaves_a_replayable_transcript() -> None:
    from app.modules.finance_os.platform_ai_runtime.loop import history

    calls = [{"type": "tool_use", "id": "a", "name": "resolve_party", "input": {}}, {"type": "tool_use", "id": "b", "name": "entity_search", "input": {}}]
    messages = [{"role": "user", "content": "pay acme"}, {"role": "assistant", "content": calls}]
    closed = history.close_turn(messages, [{"id": "a", "output": {"status": "needs_input"}}], "Which Acme?")
    results = closed[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["a", "b"]
    assert "needs_input" in results[0]["content"] and "skipped" in results[1]["content"]
    assert closed[-1] == {"role": "assistant", "content": "Which Acme?"}


def test_oversized_history_starts_a_new_conversation(monkeypatch) -> None:
    from app.modules.finance_os.platform_ai_runtime.loop import history

    fake = _redis(monkeypatch)
    history.save(ORG, "u1", "g1", [{"role": "user", "content": "x"}])
    history.save(ORG, "u1", "g1", [{"role": "user", "content": "x" * 700_000}])
    assert history.load(ORG, "u1", "g1") == []


def test_loop_events_are_pushed_as_they_happen() -> None:
    pushed: list[dict] = []
    outcome = run_native_loop("Show vendor acme", org_id=ORG, model=Recording(), sandbox=SandboxStore(), on_event=pushed.append)
    assert outcome.status == "completed"
    assert pushed[0] == {"type": "status", "stage": "started"}
    assert {"type": "tool", "name": "entity_search", "status": "ok"} in pushed
    assert pushed == list(outcome.events)


def test_read_guard_runs_once_per_message(monkeypatch) -> None:
    import importlib

    calls: list[str] = []
    module = importlib.import_module("app.modules.erp.accounts_payable.security.ap_guard")
    monkeypatch.setattr(module, "require_ap_read", lambda context: calls.append(context.user_id))
    token = native_loop._READ_CHECKS.set({})
    try:
        for entity in ("vendor", "ap_invoice", "vendor"):
            assert native_loop._read_denied(entity, org_id=ORG, user_id="u1", roles=[], attrs={}) is None
    finally:
        native_loop._READ_CHECKS.reset(token)
    assert calls == ["u1"]  # vendor and ap_invoice share the AP guard
    native_loop._read_denied("vendor", org_id=ORG, user_id="u1", roles=[], attrs={})
    assert len(calls) == 2  # outside a message nothing is remembered


def test_live_questions_are_not_caught_by_sandbox_keyword_rules(monkeypatch) -> None:
    _redis(monkeypatch)
    for question in ("How many payments did we make in 2020?", "Show our provisions for audit fees."):
        model = _Echo()
        outcome = run_native_loop(question, org_id=ORG, model=model)
        assert model.seen, question  # reached the model instead of a canned reply
        assert outcome.status == "completed"


def test_another_user_cannot_continue_my_conversation(monkeypatch) -> None:
    _redis(monkeypatch)
    mine = run_native_loop("Which vendors are overdue?", org_id=ORG, user_id="alice", model=_Echo())
    model = _Echo()
    run_native_loop("And the second one?", org_id=ORG, user_id="bob", model=model, goal_id=mine.goal_id)
    assert [m["role"] for m in model.seen[0]] == ["system", "user"]  # bob starts empty
