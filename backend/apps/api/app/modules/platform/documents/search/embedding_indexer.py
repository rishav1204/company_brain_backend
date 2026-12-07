from __future__ import annotations

from app.services.llm_provider import llm_provider


def make_embedding(text: str, *, org_id: str) -> list[float]:
    """Return a real embedding for this organisation. Never a zero or hash vector."""
    if not org_id or org_id == "system":
        raise RuntimeError("Embeddings require the tenant org id")
    return llm_provider.generate_embedding(org_id=org_id, text=text)
