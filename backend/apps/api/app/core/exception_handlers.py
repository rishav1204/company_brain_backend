"""Global API exception handlers — always return JSON (never plain-text 500)."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None) or request.headers.get("x-request-id")


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return str(value)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        logger.warning(
            "Request validation failed: %s %s errors=%s",
            request.method,
            request.url.path,
            len(exc.errors()),
        )
        return JSONResponse(
            status_code=422,
            content={
                "detail": _json_safe(exc.errors()),
                "path": request.url.path,
                "request_id": _request_id(request),
            },
        )

    @app.exception_handler(HTTPException)
    async def fastapi_http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail,
                "path": request.url.path,
                "request_id": _request_id(request),
            },
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(StarletteHTTPException)
    async def starlette_http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail,
                "path": request.url.path,
                "request_id": _request_id(request),
            },
        )

    from app.modules.platform.billing.exceptions import BillingDenied
    from app.services.ai_gateway.gateway import AIBudgetExceededError

    @app.exception_handler(BillingDenied)
    async def billing_denied_handler(request: Request, exc: BillingDenied) -> JSONResponse:
        logger.warning("Billing denied on %s %s: %s", request.method, request.url.path, exc.message)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.message,
                "code": exc.code,
                "balance": getattr(exc, "balance", None),
                "required": getattr(exc, "required", None),
                "upgrade_required": exc.upgrade_required,
                "path": request.url.path,
                "request_id": _request_id(request),
            },
        )

    @app.exception_handler(AIBudgetExceededError)
    async def ai_budget_handler(request: Request, exc: AIBudgetExceededError) -> JSONResponse:
        logger.warning("AI budget exceeded on %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(
            status_code=402,
            content={
                "detail": str(exc),
                "code": "ai_budget_exceeded",
                "path": request.url.path,
                "request_id": _request_id(request),
            },
        )

    @app.exception_handler(PermissionError)
    async def permission_error_handler(request: Request, exc: PermissionError) -> JSONResponse:
        logger.warning("Permission denied on %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(
            status_code=403,
            content={
                "detail": str(exc),
                "path": request.url.path,
                "request_id": _request_id(request),
            },
        )

    from psycopg import errors as pg_errors

    def _db_error_response(request: Request, exc: Exception, status_code: int, detail: str) -> JSONResponse:
        diag = getattr(exc, "diag", None)
        logger.warning(
            "DB constraint error on %s %s: %s (%s)",
            request.method,
            request.url.path,
            exc.__class__.__name__,
            getattr(diag, "constraint_name", None),
        )
        return JSONResponse(
            status_code=status_code,
            content={
                "detail": detail,
                "error_type": exc.__class__.__name__,
                "constraint": getattr(diag, "constraint_name", None),
                "db_detail": getattr(diag, "message_detail", None),
                "path": request.url.path,
                "request_id": _request_id(request),
            },
        )

    @app.exception_handler(pg_errors.UniqueViolation)
    async def unique_violation_handler(request: Request, exc: Exception) -> JSONResponse:
        return _db_error_response(request, exc, 409, "A record with the same unique value already exists")

    @app.exception_handler(pg_errors.ForeignKeyViolation)
    async def fk_violation_handler(request: Request, exc: Exception) -> JSONResponse:
        detail_text = str(getattr(getattr(exc, "diag", None), "message_detail", "") or "")
        if "is not present in table" in detail_text:
            return _db_error_response(request, exc, 422, "A referenced record does not exist")
        return _db_error_response(request, exc, 409, "Record is still referenced by other records")

    @app.exception_handler(pg_errors.CheckViolation)
    async def check_violation_handler(request: Request, exc: Exception) -> JSONResponse:
        return _db_error_response(request, exc, 422, "A field has a value that is not allowed")

    @app.exception_handler(pg_errors.NotNullViolation)
    async def not_null_violation_handler(request: Request, exc: Exception) -> JSONResponse:
        column = getattr(getattr(exc, "diag", None), "column_name", None)
        return _db_error_response(request, exc, 422, f"Missing required value{f': {column}' if column else ''}")

    @app.exception_handler(pg_errors.InvalidTextRepresentation)
    async def invalid_text_handler(request: Request, exc: Exception) -> JSONResponse:
        if request.method in {"GET", "HEAD"}:
            if request.path_params:
                return _db_error_response(request, exc, 404, "Not found (invalid identifier)")
            logger.exception("Invalid value cast on %s %s", request.method, request.url.path)
            return JSONResponse(
                status_code=500,
                content={
                    "detail": "Internal server error",
                    "error_type": exc.__class__.__name__,
                    "path": request.url.path,
                    "request_id": _request_id(request),
                },
            )
        return _db_error_response(request, exc, 422, "A field has an invalid format (for example, a malformed id)")

    try:
        from psycopg_pool import PoolTimeout
    except ImportError:  # pragma: no cover
        PoolTimeout = None

    if PoolTimeout is not None:

        @app.exception_handler(PoolTimeout)
        async def pool_timeout_handler(request: Request, exc: Exception) -> JSONResponse:
            logger.error("Database pool exhausted on %s %s", request.method, request.url.path)
            return JSONResponse(
                status_code=503,
                content={
                    "detail": "Service is busy, please retry",
                    "error_type": "PoolTimeout",
                    "path": request.url.path,
                    "request_id": _request_id(request),
                },
                headers={"Retry-After": "2"},
            )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Internal server error",
                "error_type": exc.__class__.__name__,
                "path": request.url.path,
                "request_id": _request_id(request),
            },
        )
