from __future__ import annotations

from fastapi import Depends

from app.api.deps import build_request_context
from app.core.request_context import RequestContext
from app.modules.erp.security.access_guard import require_erp_mutation_access, require_erp_read_access
from app.modules.platform.billing.security.billing_enforce import enforce_billing

_ADMIN_KEYS = ["erp.assets.admin", "assets.admin", "asset.admin"]


def _mutation(context: RequestContext, *, action: str, detail: str) -> RequestContext:
    enforce_billing(context.org_id, "assets")
    keys = [f"erp.assets.{action}", f"asset.{action}", *_ADMIN_KEYS]
    require_erp_mutation_access(context, permission_keys=keys, detail=detail)
    return context


def require_asset_create(context: RequestContext = Depends(build_request_context)) -> RequestContext:
    return _mutation(context, action="create", detail="Asset create required")


def require_asset_capitalize(context: RequestContext = Depends(build_request_context)) -> RequestContext:
    return _mutation(context, action="capitalize", detail="Asset capitalize required")


def require_asset_depreciate(context: RequestContext = Depends(build_request_context)) -> RequestContext:
    return _mutation(context, action="depreciate", detail="Asset depreciate required")


def require_asset_transfer(context: RequestContext = Depends(build_request_context)) -> RequestContext:
    return _mutation(context, action="transfer", detail="Asset transfer required")


def require_asset_impair(context: RequestContext = Depends(build_request_context)) -> RequestContext:
    return _mutation(context, action="impair", detail="Asset impair required")


def require_asset_dispose(context: RequestContext = Depends(build_request_context)) -> RequestContext:
    return _mutation(context, action="dispose", detail="Asset dispose required")


def require_asset_read(context: RequestContext = Depends(build_request_context)) -> RequestContext:
    enforce_billing(context.org_id, "assets")
    require_erp_read_access(
        context,
        permission_keys=[
            "asset.read",
            "assets.read",
            "erp.assets.read",
            "erp.assets.admin",
            "assets.admin",
            "asset.admin",
        ],
        detail="Asset read required",
    )
    return context
