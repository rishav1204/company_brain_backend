"""Re-read a confirmed draft and compare it with the card that was approved."""

from __future__ import annotations

from typing import Any

from app.modules.finance_os.platform_ai_runtime.loop.cards import flatten_record, records_match

_REREAD = {
    "ap": (
        "app.modules.erp.accounts_payable.services.invoice_service",
        "invoice_service",
        "get_invoice",
        "invoice_id",
    ),
    "ar": (
        "app.modules.erp.accounts_receivable.services.sales_invoice_service",
        "sales_invoice_service",
        "get_invoice",
        "invoice_id",
    ),
    "journals": (
        "app.modules.erp.journals.services.journal_service",
        "journal_service",
        "get",
        "journal_id",
    ),
    "vouchers": (
        "app.modules.erp.vouchers.services.voucher_service",
        "voucher_service",
        "get",
        "voucher_id",
    ),
}


def stamp_ai_origin(tool: str, method: str, kwargs: dict, attrs: dict | None) -> dict:
    """Mark drafts the card confirm created. Only fields the ERP method already accepts."""
    stamped = dict(kwargs)
    goal_id = str((attrs or {}).get("goal_id") or (attrs or {}).get("conversation_id") or "")
    origin = {"created_by_ai": True, "conversation_id": goal_id}
    if (tool, method) in {("ap", "create_invoice"), ("ar", "create_invoice"), ("vouchers", "create")}:
        meta = dict(stamped.get("metadata") or {})
        meta.update(origin)
        stamped["metadata"] = meta
    if (tool, method) == ("journals", "create_draft"):
        stamped.setdefault("source_type", "ai")
        if goal_id:
            stamped.setdefault("source_id", goal_id)
    return stamped


def entity_id_of(result: dict) -> str | None:
    if result.get("entity_id"):
        return str(result["entity_id"])
    flat = flatten_record(result.get("result") if isinstance(result.get("result"), dict) else result)
    if flat.get("id"):
        return str(flat["id"])
    return None


def reread(org_id: str, tool: str, entity_id: str) -> dict:
    spec = _REREAD.get(tool)
    if not spec:
        raise ValueError(f"No re-read is registered for {tool}.")
    module, service, fn, param = spec
    from app.modules.erp.query_services.dispatch import invoke_read, register_read_target

    register_read_target(module, service, fn)
    saved = invoke_read(
        org_id,
        module=module,
        service=service,
        fn=fn,
        kwargs={param: entity_id},
    )
    if not isinstance(saved, dict):
        raise ValueError("The re-read did not return the draft.")
    return saved


def verify_write(org_id: str, tool: str, payload: dict, result: dict) -> dict[str, Any]:
    if result.get("status") != "completed":
        return {"ok": False, "detail": str(result.get("detail") or "The draft was not saved.")}
    entity_id = entity_id_of(result)
    if not entity_id:
        return {"ok": False, "detail": "The write returned no id to re-read."}
    try:
        saved = reread(org_id, tool, entity_id)
    except Exception as exc:
        return {"ok": False, "detail": f"Re-read failed: {exc}", "entity_id": entity_id}
    if not records_match(saved, payload):
        return {
            "ok": False,
            "detail": "The saved draft does not match the card.",
            "entity_id": entity_id,
            "saved": saved,
        }
    return {"ok": True, "detail": "verified", "entity_id": entity_id, "saved": saved}
