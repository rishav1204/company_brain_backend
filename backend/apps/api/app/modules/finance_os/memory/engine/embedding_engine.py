from __future__ import annotations

from app.services.llm_provider import llm_provider
from app.services.logger import log_event


class EmbeddingUnavailable(RuntimeError):
    """The embedding provider did not return a real vector. Do not store a substitute."""


def embed_text(org_id: str, text: str) -> list[float]:
    cleaned = (text or "").strip()
    if not cleaned:
        raise EmbeddingUnavailable("empty text")
    try:
        return llm_provider.generate_embedding(org_id=org_id, text=cleaned[:8000])
    except Exception as exc:
        log_event("embedding.unavailable", org_id=org_id, detail=str(exc)[:300])
        try:
            from app.modules.finance_os.memory.engine.embedding_queue import record_failure

            record_failure(org_id, source="memory", source_id="query", detail=str(exc))
        except Exception:
            pass
        raise EmbeddingUnavailable(str(exc)) from exc
