"""T0 read, T1 draft, T2 commit. Commit steps are never executed by the model."""

from __future__ import annotations

_COMMIT_METHODS = {
    "submit",
    "submit_for_approval",
    "submit_for_review",
    "submit_po",
    "submit_claim",
    "submit_return",
    "submit_close",
    "approve",
    "post",
    "file",
    "close",
    "init_close",
    "confirm_grn",
    "receive",
}


def tier_for(spec) -> str:
    if getattr(spec, "read_only", False):
        return "T0"
    method = str(getattr(spec, "method", "") or "").lower()
    if method in _COMMIT_METHODS or method.startswith("submit"):
        return "T2"
    # The spec's own security metadata also marks commits, so a new method name cannot slip through as a draft.
    if str(getattr(spec, "mutation_type", "") or "") in {"submit", "execute"}:
        return "T2"
    if str(getattr(spec, "rollback_policy", "") or "") == "irreversible":
        return "T2"
    return "T1"


def is_commit_name(tool: str, method: str) -> bool:
    method_l = (method or "").lower()
    tool_l = (tool or "").lower()
    if method_l in _COMMIT_METHODS or method_l.startswith("submit"):
        return True
    if tool_l in {"journal", "journals"} and method_l in {"post", "approve"}:
        return True
    if method_l in {"execute", "file_return"}:
        return True
    return False
