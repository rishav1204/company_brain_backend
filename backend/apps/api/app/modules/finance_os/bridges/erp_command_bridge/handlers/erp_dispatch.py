"""Allowlisted ERP mutation dispatch — the only place Finance OS may force-load ERP write services."""

from __future__ import annotations

import importlib
import inspect
from typing import Any, Callable

from app.modules.finance_os.bridges.erp_command_bridge.exceptions import CommandTargetNotAllowlisted

_MUTATION_ALLOWLIST: set[tuple[str, str, str]] = set()
_CACHE: dict[tuple[str, str, str], Callable[..., Any]] = {}
# Branch scope the runtime adds from the user's role; only passed to ERP functions that take it.
_SCOPE_KWARGS = ("branch_ids", "branch_id")


def _drop_unaccepted_scope(bound: Callable[..., Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    try:
        params = inspect.signature(bound).parameters
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k not in _SCOPE_KWARGS or k in params}


def _check_arguments(bound: Callable[..., Any], kwargs: dict[str, Any], org_style: str, label: str) -> None:
    """Turn a bad argument set into a ValueError the model and the user can read, instead of a TypeError."""
    try:
        params = inspect.signature(bound).parameters
    except (TypeError, ValueError):
        return
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return
    names = [n for n in params if n != "org_id"]
    unknown = sorted(k for k in kwargs if k not in params)
    if unknown:
        raise ValueError(f"{label} does not take {', '.join(unknown)}. It takes: {', '.join(names)}.")
    missing = [
        n for n, p in params.items()
        if n != "org_id" and p.default is inspect.Parameter.empty and n not in kwargs
        and p.kind in (inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        and not (org_style == "first" and n == next(iter(params)))
    ]
    if missing:
        raise ValueError(f"{label} needs {', '.join(missing)}.")


def register_mutation_target(module: str, service: str, fn: str) -> None:
    if not module.startswith("app.modules.erp."):
        raise ValueError(f"mutation target must be ERP: {module}")
    if ".repositories." in module:
        raise ValueError(f"mutations must not target repositories: {module}")
    _MUTATION_ALLOWLIST.add((module, service, fn))


def register_mutation_targets(items: list[tuple[str, str, str]]) -> None:
    for m, s, f in items:
        register_mutation_target(m, s, f)


def is_allowlisted(module: str, service: str, fn: str) -> bool:
    return (module, service, fn) in _MUTATION_ALLOWLIST


def dispatch_erp_call(
    org_id: str,
    *,
    module: str,
    service: str,
    fn: str,
    kwargs: dict[str, Any],
    org_style: str = "first",
) -> Any:
    key = (module, service, fn)
    if key not in _MUTATION_ALLOWLIST:
        raise CommandTargetNotAllowlisted(f"erp_mutation_not_allowlisted:{module}.{service}.{fn}")
    if key not in _CACHE:
        mod = importlib.import_module(module)
        svc = getattr(mod, service)
        bound = getattr(svc, fn)
        if not callable(bound):
            raise ValueError(f"not_callable:{module}.{service}.{fn}")
        _CACHE[key] = bound
    bound = _CACHE[key]
    kwargs = _drop_unaccepted_scope(bound, kwargs)
    _check_arguments(bound, kwargs, org_style, f"{service}.{fn}")
    if org_style == "kw":
        return bound(org_id=org_id, **kwargs)
    return bound(org_id, **kwargs)
