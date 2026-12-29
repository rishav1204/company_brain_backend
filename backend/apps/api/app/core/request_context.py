from contextvars import ContextVar
from dataclasses import dataclass
from uuid import uuid4


@dataclass
class RequestContext:
    request_id: str
    org_id: str
    user_id: str
    roles: list[str]
    trace_id: str | None = None
    ip_address: str | None = None
    user_agent: str | None = None
    source_acl: list[str] | None = None
    attrs: dict | None = None
    permissions: list[str] | None = None
    session_id: str | None = None
    auth_method: str = "jwt"
    api_key_id: str | None = None
    api_key_scopes: list[str] | None = None
    company_id: str | None = None

    @property
    def user(self) -> "RequestContext":
        # Backwards-compat: some guards/routes expect `context.user`.
        return self

    def get(self, key: str, default=None):
        """Dict-style access for guards written against the old `user: dict` shape."""
        value = getattr(self, key, None)
        return default if value is None else value


_context: ContextVar[RequestContext | None] = ContextVar("request_context", default=None)
# FastAPI runs sync dependencies and sync routes in separate worker threads, each with a copy of the
# request's context, so a ContextVar set in build_request_context never reaches the route. A mutable
# holder created once per request (RequestMiddleware) is shared by every copy, so the route sees it.
_holder: ContextVar[dict | None] = ContextVar("request_context_holder", default=None)


def begin_request_scope() -> None:
    _holder.set({})


def set_request_context(
    org_id: str,
    user_id: str,
    roles: list[str],
    source_acl: list[str] | None = None,
    attrs: dict | None = None,
    permissions: list[str] | None = None,
    session_id: str | None = None,
    auth_method: str = "jwt",
    api_key_id: str | None = None,
    api_key_scopes: list[str] | None = None,
    trace_id: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> RequestContext:
    rid = str(uuid4())
    context = RequestContext(
        request_id=rid,
        org_id=org_id,
        user_id=user_id,
        roles=roles,
        trace_id=trace_id or rid,
        ip_address=ip_address,
        user_agent=user_agent,
        source_acl=source_acl or [],
        attrs=attrs or {},
        permissions=permissions or [],
        session_id=session_id,
        auth_method=auth_method,
        api_key_id=api_key_id,
        api_key_scopes=api_key_scopes or [],
    )
    _context.set(context)
    holder = _holder.get()
    if holder is not None:
        holder["ctx"] = context
    return context


def _current() -> RequestContext | None:
    current = _context.get()
    if current is not None:
        return current
    holder = _holder.get()
    return holder.get("ctx") if holder else None


def get_request_context() -> RequestContext:
    current = _current()
    if current is None:
        raise RuntimeError("Request context has not been initialized")
    return current


def try_get_request_context() -> RequestContext | None:
    return _current()
