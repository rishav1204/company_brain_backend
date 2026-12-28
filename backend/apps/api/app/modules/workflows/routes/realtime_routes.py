from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from app.modules.workflows.middleware.workflow_permission_guard import require_workflow_permission
from app.modules.workflows.services.realtime_hub import workflow_realtime_hub

router = APIRouter(prefix="/workflows/events", tags=["workflow-realtime"])


@router.get("/stream")
def workflow_event_stream(
    context=Depends(require_workflow_permission("workflow.read")),
    cursor: int = Query(default=0, ge=0),
):
    events, next_cursor = workflow_realtime_hub.since(context.org_id, cursor)
    payload = {"request_id": context.request_id, "events": events, "next_cursor": next_cursor}
    return payload


@router.get("/stream/sse")
async def workflow_sse(request: Request, context=Depends(require_workflow_permission("workflow.read"))):
    # Must stay async: a sync generator runs in the shared threadpool and, while no
    # events arrive, never returns control, so each closed tab would pin a thread forever.
    async def generate():
        cursor = await asyncio.to_thread(workflow_realtime_hub.latest, context.org_id)  # new events only
        while not await request.is_disconnected():
            events, cursor = await asyncio.to_thread(workflow_realtime_hub.since, context.org_id, cursor)
            for event in events:
                yield f"data: {json.dumps(event)}\n\n"
            if not events:
                yield ": keep-alive\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(generate(), media_type="text/event-stream")
