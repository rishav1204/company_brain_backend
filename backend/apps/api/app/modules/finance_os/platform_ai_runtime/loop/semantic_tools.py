"""Catalog entry points for generic reads. They call the semantic registry."""

from __future__ import annotations

from app.modules.finance_os.platform_ai_runtime.loop.semantic import register_live_entities, semantic_registry


class SemanticToolService:
    def search(self, org_id: str, *, entity: str = "vendor", query: str | None = None, limit: int = 20, **kwargs) -> dict:
        del kwargs
        register_live_entities()
        return semantic_registry.search(org_id, entity=entity, query=query, limit=limit)

    def get(self, org_id: str, *, entity: str = "vendor", entity_id: str = "", **kwargs) -> dict:
        del kwargs
        register_live_entities()
        return semantic_registry.get(org_id, entity=entity, entity_id=entity_id)

    def aggregate(self, org_id: str, *, entity: str = "ap_invoice", field: str = "amount", query: str | None = None, **kwargs) -> dict:
        del kwargs
        register_live_entities()
        return semantic_registry.aggregate(org_id, entity=entity, field=field, query=query)

    def open_items(self, org_id: str, *, entity: str = "ap_invoice", **kwargs) -> dict:
        return self.search(org_id, entity=entity, query="open", **kwargs)

    def related(self, org_id: str, *, entity: str = "vendor", entity_id: str = "", **kwargs) -> dict:
        del kwargs
        register_live_entities()
        return semantic_registry.search(org_id, entity=entity, query=entity_id, limit=20)


semantic_tool_service = SemanticToolService()
