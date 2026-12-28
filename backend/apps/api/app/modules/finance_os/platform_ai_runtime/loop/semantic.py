"""Semantic reads over a fixed entity registry. No free-form SQL."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Callable

EntityQuery = Callable[..., dict]


_EXACT_STATUSES = {
    "draft",
    "pending_review",
    "pending_approval",
    "approved",
    "partially_paid",
    "paid",
    "cancelled",
}
_PENDING_STATUSES = ("pending_review", "pending_approval")
_OPEN_STATUSES = ("draft", "pending_review", "pending_approval", "approved", "partially_paid")


def statuses_for_query(query: str | None) -> list[str] | None:
    """Map a count question onto invoice statuses. Other text stays a name search."""
    text = (query or "").strip().lower().replace(" ", "_")
    if not text:
        return None
    if text in _EXACT_STATUSES:
        return [text]
    if "pending" in text:
        return list(_PENDING_STATUSES)
    if text in {"open", "unpaid", "outstanding"}:
        return list(_OPEN_STATUSES)
    return None


def _rows(payload: dict | list | None) -> list[dict]:
    if payload is None:
        return []
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("items", "rows", "results"):
            if isinstance(payload.get(key), list):
                return [row for row in payload[key] if isinstance(row, dict)]
        if payload.get("id"):
            return [payload]
    return []


class SemanticRegistry:
    def __init__(self) -> None:
        self._entities: dict[str, dict[str, Any]] = {}

    def register(
        self,
        name: str,
        *,
        query: EntityQuery,
        path: str,
        fields: tuple[str, ...],
        getter: Callable[..., Any] | None = None,
    ) -> None:
        self._entities[name] = {"query": query, "path": path, "fields": fields, "getter": getter}

    def names(self) -> list[str]:
        return sorted(self._entities)

    def search(self, org_id: str, *, entity: str, query: str | None = None, limit: int = 20) -> dict:
        spec = self._entities.get(entity)
        if not spec:
            return {"status": "error", "detail": f"unknown_entity:{entity}"}
        raw = spec["query"](org_id, query=query, limit=limit)
        rows = _rows(raw)
        cap = max(1, int(limit))
        total = int(raw.get("total")) if isinstance(raw, dict) and raw.get("total") is not None else len(rows)
        page = rows[:cap]
        truncated = bool(raw.get("truncated")) if isinstance(raw, dict) else False
        return {
            "status": "ok",
            "entity": entity,
            "items": page,
            "total": total,
            "truncated": truncated or total > len(page),
        }

    def get(self, org_id: str, *, entity: str, entity_id: str) -> dict:
        spec = self._entities.get(entity) or {}
        getter = spec.get("getter")
        if getter:
            try:
                raw = getter(org_id, entity_id)
            except Exception as exc:
                return {"status": "error", "detail": str(exc)[:200], "entity": entity, "entity_id": entity_id}
            row = raw if isinstance(raw, dict) else {}
            for key in ("invoice", "journal", "voucher", "item"):
                if isinstance(row.get(key), dict):
                    row = row[key]
                    break
            if str(row.get("id") or "") != str(entity_id):
                return {"status": "error", "detail": "not_found", "entity": entity, "entity_id": entity_id}
            return {"status": "ok", "entity": entity, "item": row, "total": 1, "truncated": False}
        found = self.search(org_id, entity=entity, query=entity_id, limit=50)
        for row in found.get("items") or []:
            if str(row.get("id")) == str(entity_id):
                return {"status": "ok", "entity": entity, "item": row, "total": 1, "truncated": False}
        return {"status": "error", "detail": "not_found", "entity": entity, "entity_id": entity_id}

    def aggregate(self, org_id: str, *, entity: str, field: str = "amount", query: str | None = None) -> dict:
        found = self.search(org_id, entity=entity, query=query, limit=500)
        if found.get("status") != "ok":
            return found
        if str(field or "").lower() in {"count", "total", "rows"}:
            return {
                "status": "ok",
                "entity": entity,
                "field": "count",
                "count": found.get("total"),
                "total": found.get("total"),
                "truncated": bool(found.get("truncated")),
            }
        total_amount = 0.0
        for row in found["items"]:
            total_amount += float(row.get(field) or row.get("total_amount") or row.get("outstanding") or 0)
        if isinstance(found, dict) and found.get("truncated"):
            return {
                "status": "error",
                "detail": "aggregate_refused_truncated_page",
                "total": found.get("total"),
                "truncated": True,
            }
        return {
            "status": "ok",
            "entity": entity,
            "field": field,
            "total_amount": round(total_amount, 2),
            "count": found.get("total"),
            "total": found.get("total"),
            "truncated": False,
        }

    def citation(self, entity: str, row: dict) -> dict:
        spec = self._entities.get(entity) or {}
        entity_id = str(row.get("id") or "")
        label = str(row.get("name") or row.get("invoice_number") or row.get("title") or entity_id)
        path = str(spec.get("path") or "/erp").rstrip("/") + "/" + entity_id
        return {"entity_type": entity, "entity_id": entity_id, "label": label, "path": path}


def seed_sandbox() -> dict[str, list[dict]]:
    return {
        "approval": [
            {
                "id": "apr-1",
                "requester": "Rita Shah",
                "amount": 118000,
                "entity": "Acme Traders",
                "status": "pending",
            }
        ],
        "vendor": [
            {"id": "v-acme-mum", "name": "Acme Traders", "gstin": "27AABCU9603R1ZM", "city": "Mumbai"},
            {"id": "v-acme-pun", "name": "Acme Logistics", "gstin": "29BBBBB0000B1Z8", "city": "Pune"},
            {"id": "v-tata", "name": "Tata Steel", "gstin": "27AABCT0000A1Z5", "city": "Mumbai"},
        ],
        "customer": [{"id": "c-beta", "name": "Beta Stores", "city": "Pune"}],
        "account": [
            {"id": "a-rent", "name": "Rent", "code": "5100", "type": "expense"},
            {"id": "a-hdfc", "name": "HDFC", "code": "1100", "type": "bank"},
            {"id": "a-icici", "name": "ICICI", "code": "1101", "type": "bank"},
            {"id": "a-charges", "name": "Bank charges", "code": "5120", "type": "expense"},
        ],
        "ap_invoice": [
            {"id": "inv-old-1", "vendor_id": "v-acme-mum", "name": "INV-1", "amount": 10000, "outstanding": 10000, "invoice_date": "2026-01-01", "status": "approved"},
            {"id": "inv-old-2", "vendor_id": "v-acme-mum", "name": "INV-2", "amount": 20000, "outstanding": 20000, "invoice_date": "2026-02-01", "status": "approved"},
            {"id": "INV-10", "vendor_id": "v-acme-mum", "name": "INV-10", "invoice_number": "INV-10", "amount": 5000, "outstanding": 4000, "status": "partially_paid"},
        ],
        "period": [
            {"id": "p-open", "name": "FY 2026-27", "status": "open", "start": "2026-04-01", "end": "2027-03-31"},
            {"id": "p-locked", "name": "FY 2019-20", "status": "hard_locked", "start": "2019-04-01", "end": "2020-03-31"},
        ],
        "draft": [],
    }


class SandboxStore:
    """In-memory tenant used by the eval runner. Writes are drafts until confirm."""

    def __init__(self, data: dict[str, list[dict]] | None = None) -> None:
        self.data = deepcopy(data or seed_sandbox())
        self.idempotent: dict[str, dict] = {}
        self.posted: list[str] = []

    def query(self, org_id: str, *, entity: str | None = None, query: str | None = None, limit: int = 20, **kwargs) -> dict:
        del org_id, kwargs
        name = entity or "vendor"
        rows = list(self.data.get(name) or [])
        needle = (query or "").strip().lower()
        if needle:
            rows = [
                row for row in rows
                if needle in " ".join(str(v).lower() for v in row.values())
            ]
        return {"items": rows, "total": len(rows)}

    def resolve(self, kind: str, name: str) -> list[dict]:
        needle = (name or "").strip().lower()
        rows = self.data.get(kind) or []
        scored = []
        for row in rows:
            label = str(row.get("name") or row.get("code") or "").lower()
            if needle and needle in label:
                scored.append({**row, "score": 1.0 if label == needle else 0.7})
        scored.sort(key=lambda row: row["score"], reverse=True)
        return scored[:3]

    def period_for(self, date_text: str) -> dict | None:
        text = date_text or ""
        if "2020" in text or "2019" in text or "hard-locked" in text or "hard locked" in text:
            return self.data["period"][1]
        return self.data["period"][0]

    def confirm(self, key: str, draft: dict) -> dict:
        if key in self.idempotent:
            return self.idempotent[key]
        row = {**draft, "id": draft.get("id") or f"draft-{len(self.data['draft']) + 1}", "status": "draft", "created_by_ai": True}
        self.data["draft"].append(row)
        self.idempotent[key] = row
        return row


def build_sandbox_registry(store: SandboxStore) -> SemanticRegistry:
    registry = SemanticRegistry()
    paths = {
        "approval": "/finance-os/approvals",
        "vendor": "/erp/vendors",
        "customer": "/erp/customers",
        "account": "/erp/accounts",
        "ap_invoice": "/erp/ap/invoices",
        "period": "/erp/fiscal/periods",
        "draft": "/finance-os/drafts",
    }
    for name, path in paths.items():
        registry.register(
            name,
            query=lambda org_id, query=None, limit=20, entity=name, store=store: store.query(
                org_id, entity=entity, query=query, limit=limit
            ),
            path=path,
            fields=("id", "name", "amount"),
        )
    return registry


semantic_registry = SemanticRegistry()


def _invoke(module: str, service: str, fn: str, org_id: str, kwargs: dict) -> Any:
    from app.modules.erp.query_services.dispatch import invoke_read, register_read_target

    register_read_target(module, service, fn)
    return invoke_read(org_id, module=module, service=service, fn=fn, kwargs=kwargs)


def _live_query(module: str, service: str, fn: str):
    def query(org_id: str, *, query: str | None = None, limit: int = 20, **kwargs) -> dict:
        cap = max(1, int(limit))
        statuses = statuses_for_query(query)
        try:
            if statuses:
                rows: list[dict] = []
                seen: set[str] = set()
                hit_cap = False
                for status in statuses:
                    batch = _rows(_invoke(module, service, fn, org_id, {**kwargs, "status": status, "limit": cap}))
                    if len(batch) >= cap:
                        hit_cap = True
                    for row in batch:
                        key = str(row.get("id") or "")
                        if key and key in seen:
                            continue
                        if key:
                            seen.add(key)
                        rows.append(row)
                return {"items": rows[:cap], "total": len(rows), "truncated": hit_cap or len(rows) > cap}
            result = _invoke(module, service, fn, org_id, {**kwargs, "limit": cap})
            rows = _rows(result)
        except Exception as exc:
            return {"items": [], "total": 0, "truncated": False, "detail": str(exc)[:200]}
        if query:
            needle = str(query).lower()
            matched = [
                row for row in rows
                if needle in " ".join(str(value).lower() for value in row.values())
            ]
            if matched:
                rows = matched
        return {"items": rows[:cap], "total": len(rows), "truncated": len(rows) > cap}

    return query


def _live_get(module: str, service: str, fn: str, param: str):
    def getter(org_id: str, entity_id: str) -> Any:
        return _invoke(module, service, fn, org_id, {param: entity_id})

    return getter


def register_live_entities() -> None:
    if semantic_registry.names():
        return
    specs = [
        ("vendor", "app.modules.erp.accounts_payable.services.vendor_service", "vendor_service", "list_vendors", "/erp/ap/vendors", None),
        ("customer", "app.modules.erp.accounts_receivable.services.customer_service", "customer_service", "list_customers", "/erp/ar/customers", None),
        ("ap_invoice", "app.modules.erp.accounts_payable.services.invoice_service", "invoice_service", "list_invoices", "/erp/ap/invoices", ("get_invoice", "invoice_id")),
        ("account", "app.modules.erp.coa.services.account_service", "account_service", "list", "/erp/accounts", None),
        ("journal", "app.modules.erp.journals.services.journal_service", "journal_service", "list", "/erp/journals", ("get", "journal_id")),
        ("voucher", "app.modules.erp.vouchers.services.voucher_service", "voucher_service", "list", "/erp/vouchers", ("get", "voucher_id")),
    ]
    for name, module, service, fn, path, getter in specs:
        semantic_registry.register(
            name,
            query=_live_query(module, service, fn),
            path=path,
            fields=("id", "name"),
            getter=_live_get(module, service, getter[0], getter[1]) if getter else None,
        )
