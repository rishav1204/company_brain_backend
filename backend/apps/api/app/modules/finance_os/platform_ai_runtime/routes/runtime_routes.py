from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app.api.deps import build_request_context
from app.modules.finance_os.platform_ai_runtime.repositories.goal_repository import goal_repository
from app.modules.finance_os.platform_ai_runtime.schemas.runtime_schema import (
    ConfirmActionRequest,
    CopilotChatRequest,
    CopilotChatResponse,
    GoalAlternativeRequest,
    GoalApproveRequest,
    GoalCreateRequest,
    GoalUndoRequest,
    OperationalGoalRequest,
    WorldStatePublishRequest,
)
from app.modules.finance_os.platform_ai_runtime.services.runtime_service import runtime_service
from app.modules.finance_os.platform_ai_runtime.goals.goal_manager import goal_manager
from app.modules.finance_os.agents.security.agents_guard import require_agent_read, require_agent_run

router = APIRouter(tags=["finance-os-platform-runtime"])


def _require_schema() -> None:
    if not runtime_service.schema_ready():
        raise HTTPException(status_code=503, detail="M38 schema not ready — run migration 069")


@router.get("/health")
def health() -> dict:
    return {"status": "ok", "module": "finance_os.platform_ai_runtime", "schema_ready": runtime_service.schema_ready()}


@router.get("/tools")
def list_tools(context=Depends(build_request_context)) -> dict:
    require_agent_read(context.user)
    from app.modules.finance_os.platform_ai_runtime.tools.registry import tool_registry

    return {"request_id": context.request_id, "tools": tool_registry.list_tools()}


@router.post("/goals", response_model=CopilotChatResponse)
def create_goal(request: GoalCreateRequest, context=Depends(build_request_context)) -> CopilotChatResponse:
    require_agent_run(context.user)
    _require_schema()
    message = request.title if not request.description else f"{request.title}: {request.description}"
    try:
        return runtime_service.chat(
            context.org_id,
            message=message,
            user_id=context.user_id,
            roles=context.roles,
            attrs=context.attrs,
            world_state=request.world_state,
            human_approved=request.human_approved,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/copilot/chat", response_model=CopilotChatResponse)
def copilot_chat(request: CopilotChatRequest, context=Depends(build_request_context)) -> CopilotChatResponse:
    require_agent_run(context.user)
    _require_schema()
    try:
        return runtime_service.chat(
            context.org_id,
            message=request.message,
            user_id=context.user_id,
            roles=context.roles,
            attrs=context.attrs,
            world_state=request.world_state,
            goal_id=request.goal_id,
            human_approved=request.human_approved,
            selected_alternative_index=request.selected_alternative_index,
            prep_only=request.prep_only,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/copilot/chat/stream")
def copilot_chat_stream(request: CopilotChatRequest, context=Depends(build_request_context)) -> StreamingResponse:
    require_agent_run(context.user)
    _require_schema()

    import contextvars
    import queue
    import threading

    # The chat runs in a worker; tool steps and text deltas are sent as they happen.
    # Text deltas are a preview: the final message is the one in the "done" event.
    feed: queue.Queue = queue.Queue()
    streamed = {"live": False}

    def push(event: dict) -> None:
        streamed["live"] = True
        feed.put(("event", event))

    def work() -> None:
        try:
            feed.put(("done", runtime_service.chat(
                context.org_id,
                message=request.message,
                user_id=context.user_id,
                roles=context.roles,
                attrs=context.attrs,
                world_state=request.world_state,
                goal_id=request.goal_id,
                human_approved=request.human_approved,
                selected_alternative_index=request.selected_alternative_index,
                prep_only=request.prep_only,
                on_event=push,
            )))
        except Exception as exc:
            if not isinstance(exc, ValueError):
                logging.getLogger(__name__).exception("copilot chat stream failed")
            feed.put(("error", exc))

    def events():
        threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True).start()
        while True:
            kind, item = feed.get()
            if kind == "event":
                yield f"event: {item.get('type', 'status')}\ndata: {json.dumps(item, default=str)}\n\n"
                continue
            if kind == "error":
                detail = str(item) if isinstance(item, ValueError) else "The copilot failed. Nothing was changed."
                yield f"event: error\ndata: {json.dumps({'detail': detail})}\n\n"
                return
            if not streamed["live"]:  # older (non-native) path: replay its events at the end
                for event in (item.context_summary or {}).get("events") or []:
                    yield f"event: {event.get('type', 'status')}\ndata: {json.dumps(event, default=str)}\n\n"
            yield f"event: done\ndata: {item.model_dump_json()}\n\n"
            return

    return StreamingResponse(events(), media_type="text/event-stream")


@router.post("/copilot/actions/confirm", response_model=CopilotChatResponse)
def confirm_action(request: ConfirmActionRequest, context=Depends(build_request_context)) -> CopilotChatResponse:
    require_agent_run(context.user)
    from app.core.config import settings
    from app.modules.finance_os.platform_ai_runtime.loop.cards import plan_hash
    from app.modules.finance_os.platform_ai_runtime.tools.registry import tool_registry

    expected = plan_hash(
        {"kind": request.tool, "fields": request.payload, "lines": request.payload.get("lines") or []}
    )
    if expected != request.plan_hash:
        raise HTTPException(status_code=409, detail="The payload changed since you confirmed. Nothing was written.")
    attrs = dict(context.attrs or {})
    attrs.update(
        {
            "native_loop": True,
            "card_confirmed": True,
            "user_id": context.user_id,
            "goal_id": request.goal_id,
            "conversation_id": request.goal_id,
            "idempotency_key": f"{request.goal_id}:{request.plan_hash[:16]}",
        }
    )
    result = tool_registry.execute(
        context.org_id,
        tool=request.tool,
        method=request.method,
        params=request.payload,
        actor_id=context.user_id,
        roles=context.roles,
        attrs=attrs,
        human_approved=True,
    )
    from app.modules.finance_os.platform_ai_runtime.loop.verify import verify_write

    checked = verify_write(context.org_id, request.tool, request.payload, result)
    verified = bool(checked.get("ok"))
    compensation = tool_registry.compensation_for(request.tool, request.method)
    entity_id = checked.get("entity_id")
    undo_token = f"{compensation}:{entity_id}" if compensation and entity_id else None
    from app.modules.finance_os.platform_ai_runtime.loop import history

    history.record(
        context.org_id,
        context.user_id,
        request.goal_id,
        f"I confirmed the {request.tool}.{request.method} card.",
        f"Saved and re-read {entity_id}." if verified else f"Not saved: {checked.get('detail') or 'not verified'}.",
    )
    return CopilotChatResponse(
        goal_id=request.goal_id,
        goal_run_id="",
        status="completed" if verified else "failed",
        assistant_message="The draft was saved and re-read." if verified else str(checked.get("detail") or "The draft was not verified."),
        mode="verified" if verified else "failed",
        approval_required=False,
        progress_percent=1.0 if verified else 0.0,
        context_summary={"result": result, "verified": verified, "undo_token": undo_token, "entity_id": entity_id},
    )


@router.post("/goals/{goal_id}/runs/{run_id}/approve", response_model=CopilotChatResponse)
def approve_goal_run(
    goal_id: str,
    run_id: str,
    request: GoalApproveRequest,
    context=Depends(build_request_context),
) -> CopilotChatResponse:
    require_agent_run(context.user)
    _require_schema()
    try:
        return runtime_service.approve_and_continue(
            context.org_id,
            goal_id=goal_id,
            run_id=run_id,
            user_id=request.approved_by or context.user_id,
            roles=context.roles,
            attrs=context.attrs,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/goals/{goal_id}/runs/{run_id}/continue", response_model=CopilotChatResponse)
def continue_goal_run(goal_id: str, run_id: str, context=Depends(build_request_context)) -> CopilotChatResponse:
    require_agent_run(context.user)
    _require_schema()
    try:
        return runtime_service.approve_and_continue(
            context.org_id,
            goal_id=goal_id,
            run_id=run_id,
            user_id=context.user_id,
            roles=context.roles,
            attrs=context.attrs,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/goals/{goal_id}/runs/{run_id}/undo", response_model=CopilotChatResponse)
def undo_goal_run(
    goal_id: str,
    run_id: str,
    request: GoalUndoRequest,
    context=Depends(build_request_context),
) -> CopilotChatResponse:
    require_agent_run(context.user)
    _require_schema()
    try:
        return runtime_service.undo(
            context.org_id,
            goal_id=goal_id,
            run_id=run_id,
            user_id=context.user_id,
            steps=request.steps,
            roles=context.roles,
            attrs=context.attrs,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/approvals")
def list_approvals(context=Depends(build_request_context)) -> dict:
    require_agent_read(context.user)
    items = goal_manager.list_approval_queue(context.org_id)
    return {"request_id": context.request_id, "items": [i.model_dump() for i in items], "count": len(items)}


@router.post("/goals/{goal_id}/runs/{run_id}/resume", response_model=CopilotChatResponse)
def resume_goal_run(goal_id: str, run_id: str, context=Depends(build_request_context)) -> CopilotChatResponse:
    require_agent_run(context.user)
    _require_schema()
    try:
        return runtime_service.resume_run(
            context.org_id,
            goal_id=goal_id,
            run_id=run_id,
            user_id=context.user_id,
            roles=context.roles,
            attrs=context.attrs,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/goals/{goal_id}/runs/{run_id}/alternative", response_model=CopilotChatResponse)
def apply_alternative(
    goal_id: str,
    run_id: str,
    request: GoalAlternativeRequest,
    context=Depends(build_request_context),
) -> CopilotChatResponse:
    require_agent_run(context.user)
    _require_schema()
    try:
        return runtime_service.apply_alternative(
            context.org_id,
            goal_id=goal_id,
            run_id=run_id,
            alternative_index=request.alternative_index,
            user_id=request.approved_by or context.user_id,
            roles=context.roles,
            attrs=context.attrs,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/goals")
def list_goals(context=Depends(build_request_context), status: str | None = None) -> dict:
    require_agent_read(context.user)
    items = goal_repository.list_goals(context.org_id, status=status)
    return {"request_id": context.request_id, "items": items, "count": len(items)}


@router.get("/goals/{goal_id}")
def get_goal(goal_id: str, context=Depends(build_request_context)) -> dict:
    require_agent_read(context.user)
    goal = goal_repository.get_goal(context.org_id, goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    return {"request_id": context.request_id, "goal": goal}


@router.post("/world-state")
def publish_world_state(request: WorldStatePublishRequest, context=Depends(build_request_context)) -> dict:
    """Frontend UI context bridge — continuous publish of screen/selection/filters (Wave 4)."""
    require_agent_run(context.user)
    from app.modules.finance_os.platform_ai_runtime.context.world_state_engine import world_state_engine

    published = world_state_engine.publish(
        context.org_id,
        request.world_state,
        goal_id=request.goal_id,
        user_id=context.user_id,
    )
    return {
        "request_id": context.request_id,
        "goal_id": request.goal_id,
        "world_state": published.model_dump(),
        "status": "ok",
    }


@router.get("/world-state")
def get_world_state(context=Depends(build_request_context), goal_id: str | None = None) -> dict:
    """Read current session world state (from optional goal)."""
    require_agent_read(context.user)
    from app.modules.finance_os.platform_ai_runtime.context.world_state_engine import world_state_engine

    if not goal_id:
        return {"request_id": context.request_id, "world_state": None, "goal_id": None}
    ws = world_state_engine.load_persisted(context.org_id, goal_id)
    return {
        "request_id": context.request_id,
        "goal_id": goal_id,
        "world_state": ws.model_dump() if ws else None,
    }


@router.post("/goals/operational", response_model=CopilotChatResponse)
def create_operational_goal(
    request: OperationalGoalRequest, context=Depends(build_request_context)
) -> CopilotChatResponse:
    """Create long-running operational goal (period close, AR campaign, etc.) — Wave 5."""
    require_agent_run(context.user)
    _require_schema()
    try:
        data = goal_manager.create_operational_goal(
            context.org_id,
            request,
            user_id=context.user_id,
            roles=context.roles,
        )
        # chat() returns serialized CopilotChatResponse
        return CopilotChatResponse.model_validate(data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/goals/{goal_id}/progress")
def goal_progress(goal_id: str, context=Depends(build_request_context)) -> dict:
    """Long-running goal progress snapshot (checkpoint, nodes, approval state)."""
    require_agent_read(context.user)
    snap = goal_manager.progress_snapshot(context.org_id, goal_id)
    if not snap:
        raise HTTPException(status_code=404, detail="Goal not found")
    return {"request_id": context.request_id, "progress": snap}


@router.get("/objectives")
def list_objectives(context=Depends(build_request_context)) -> dict:
    """Active Goal Memory objectives across operational goals."""
    require_agent_read(context.user)
    from app.modules.finance_os.platform_ai_runtime.autonomy.goal_memory import goal_memory

    objs = goal_memory.load_active_objectives(context.org_id)
    return {
        "request_id": context.request_id,
        "items": [o.model_dump() for o in objs],
        "count": len(objs),
    }


@router.get("/event-subscriptions")
def list_event_subscriptions(context=Depends(build_request_context)) -> dict:
    """Configurable event subscriptions for the event-driven planner."""
    require_agent_read(context.user)
    from app.modules.finance_os.platform_ai_runtime.autonomy.event_driven_planner import EVENT_SUBSCRIPTIONS

    return {"request_id": context.request_id, "subscriptions": EVENT_SUBSCRIPTIONS}


@router.get("/ai/analytics")
def ai_analytics(context=Depends(build_request_context)) -> dict:
    """Wave 6 AI usage analytics snapshot (cache-backed + optional SQL detail)."""
    require_agent_read(context.user)
    from app.services.ai_gateway.analytics import ai_usage_analytics
    from app.services.ai_gateway.budget_manager import ai_budget_manager

    snap = ai_usage_analytics.snapshot(context.org_id)
    budget = ai_budget_manager.check(context.org_id)
    recent = ai_usage_analytics.from_database(context.org_id, limit=25)
    return {
        "request_id": context.request_id,
        "analytics": snap,
        "budget": {
            "monthly_used": budget.monthly_used,
            "daily_used": budget.daily_used,
            "monthly_limit": budget.monthly_limit,
            "daily_limit": budget.daily_limit,
            "remaining_usd": budget.remaining_usd,
            "soft_warning": budget.soft_warning,
            "reason": budget.reason,
        },
        "recent_usage": recent,
    }


@router.get("/ai/gateway/health")
def ai_gateway_health(context=Depends(build_request_context)) -> dict:
    """Wave 6 gateway status + model route map (no secrets)."""
    require_agent_read(context.user)
    from app.core.config import settings
    from app.services.ai_gateway.model_router import model_router

    return {
        "request_id": context.request_id,
        "gateway_enabled": bool(settings.ai_gateway_enabled),
        "ai_enabled": bool(getattr(settings, "ai_enabled", True)),
        "provider": settings.llm_provider,
        "embedding_provider": getattr(settings, "embedding_provider", "openai"),
        "chat_model": (
            (getattr(settings, "ai_chat_model", None) or "").strip()
            or (
                getattr(settings, "anthropic_model", None)
                if (settings.llm_provider or "").lower() == "anthropic"
                else settings.openai_model
            )
        ),
        "aliases": model_router.aliases(),
        "class_routes": model_router.class_map(),
        "llm_ready": __import__("app.services.llm_provider", fromlist=["llm_provider"]).llm_provider.is_ready(),
        "embedding_ready": __import__(
            "app.services.llm_provider", fromlist=["llm_provider"]
        ).llm_provider.embedding_ready(),
    }
