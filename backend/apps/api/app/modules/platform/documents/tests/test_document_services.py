"""Document module service tests."""
from __future__ import annotations

from app.modules.platform.documents.ai.gst_extractor import gst_extractor


def test_gst_extractor_parses_amounts():
    text = "CGST 900.00 SGST 900.00 IGST 0.00 Total Amount 11800.00"
    result = gst_extractor.extract(text)
    assert result["cgst"] == 900.0
    assert result["sgst"] == 900.0
    assert result["total_amount"] == 11800.0


def test_thumbnail_worker_importable():
    from app.modules.platform.documents.workers.thumbnail_worker import process_thumbnail_job

    assert callable(process_thumbnail_job)


def test_unreadable_image_gives_empty_text_and_no_model_call(monkeypatch) -> None:
    from app.modules.platform.documents.providers import ocr_provider as mod

    monkeypatch.setattr(mod.settings, "ocr_provider", "auto", raising=False)
    monkeypatch.setattr(mod.storage_service, "signed_download_url", lambda path, expires_in_seconds: "https://signed/secret")
    monkeypatch.setattr(mod.connector_registry, "resolve_ocr", lambda provider_name: None)
    out = mod.ocr_provider.extract_text(storage_path="org/doc.png", mime_type="image/png")
    assert out["text"] == "" and out["provider"] == "none" and out["needs_review"] is True
    assert "llm_provider" not in vars(mod)  # OCR never calls a model directly


def test_cloud_connector_text_is_returned_unchanged(monkeypatch) -> None:
    from types import SimpleNamespace

    from app.modules.platform.documents.providers import ocr_provider as mod

    monkeypatch.setattr(mod.settings, "ocr_provider", "aws_textract", raising=False)
    connector = SimpleNamespace(extract_text=lambda storage_path, mime_type: {"text": "Total 1,18,000.00", "provider": "aws_textract"})
    monkeypatch.setattr(mod.connector_registry, "resolve_ocr", lambda provider_name: connector)
    assert mod.ocr_provider.extract_text(storage_path="x", mime_type="image/jpeg")["text"] == "Total 1,18,000.00"
