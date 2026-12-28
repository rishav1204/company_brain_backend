from __future__ import annotations

from app.core.config import settings
from app.modules.platform.documents.services.storage_service import storage_service
from app.modules.platform.integrations.services.connector_registry import connector_registry

# No model calls here. The old OpenAI vision path and the "hybrid cleanup" pass called the provider directly,
# outside the AI gateway (no injection screening, budget or credits); the cleanup also sent the signed download
# URL to the model and could rewrite amounts before extraction. Images now go to the cloud OCR connectors.


def _connector(name: str, *, storage_path: str, mime_type: str) -> dict | None:
    c = connector_registry.resolve_ocr(provider_name=name)
    if c is None:
        return None
    return c.extract_text(storage_path=storage_path, mime_type=mime_type)


class OCRProvider:
    def extract_text(self, *, storage_path: str, mime_type: str) -> dict:
        mt = (mime_type or "").lower()
        provider = (settings.ocr_provider or "auto").lower()
        if provider in {"aws_textract", "gcp_documentai"}:
            try:
                out = _connector(provider, storage_path=storage_path, mime_type=mime_type)
                if out is not None:
                    return out
            except Exception:
                pass

        signed_url = storage_service.signed_download_url(storage_path, expires_in_seconds=300)
        if mt in {"application/pdf"}:
            try:
                import io

                import httpx
                from pypdf import PdfReader

                with httpx.Client(timeout=30) as client:
                    resp = client.get(signed_url)
                    resp.raise_for_status()
                    raw = resp.content
                reader = PdfReader(io.BytesIO(raw))
                text = "\n\n".join((p.extract_text() or "") for p in reader.pages[:50]).strip()
                if text:  # a scanned PDF has no text layer: let a cloud OCR connector try
                    return {"text": text, "pages": len(reader.pages), "provider": "pypdf", "signed_url": signed_url}
            except Exception:
                pass
        if provider == "auto":
            for name in ("gcp_documentai", "aws_textract"):
                try:
                    out = _connector(name, storage_path=storage_path, mime_type=mime_type)
                    if out is not None:
                        return out
                except Exception:
                    continue
        # Nothing could read it: no text (never a placeholder sentence, which was saved and embedded as content).
        return {"text": "", "pages": 0, "provider": "none", "needs_review": True, "signed_url": signed_url}


ocr_provider = OCRProvider()
