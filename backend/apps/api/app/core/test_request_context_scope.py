"""Sync dependencies run in a copied context; the per-request holder must carry the context to sync routes."""

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.request_context import begin_request_scope, set_request_context, try_get_request_context


class _Scope(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        begin_request_scope()
        return await call_next(request)


def _dep():
    ctx = set_request_context(org_id="o1", user_id="u1", roles=["admin"])
    ctx.company_id = "c1"
    return ctx


def test_sync_route_sees_context_set_by_sync_dependency():
    app = FastAPI()
    app.add_middleware(_Scope)

    @app.get("/x")
    def x(_=Depends(_dep)):
        ctx = try_get_request_context()
        return {"company": ctx.company_id if ctx else None}

    assert TestClient(app).get("/x").json() == {"company": "c1"}
