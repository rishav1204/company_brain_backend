from __future__ import annotations

import json
from typing import Any

from app.modules.finance_os.invoice_ai.ai.extraction_schema import (
    agreement_confidence,
    pages_of,
    queue_review_draft,
    suggest_ledger,
    validate_fields,
)
from app.modules.finance_os.invoice_ai.ai.invoice_extractor import extract_regex
from app.services.llm_provider import LlmProvider

_LLM_SYSTEM = """You extract structured invoice data from OCR text.
Return JSON only with keys: invoice_number, vendor_name, vendor_gstin, invoice_date (YYYY-MM-DD),
due_date (YYYY-MM-DD or null), taxable_amount, gst_amount, total_amount, line_items (array of
{description, amount, gst_rate}), confidence (0-1). Use null for unknown fields."""


class InvoiceExtractor:
    def __init__(self) -> None:
        self._llm = LlmProvider()

    def extract(self, org_id: str, text: str) -> dict[str, Any]:
        regex_result = extract_regex(text)
        if not self._llm.is_ready():
            return regex_result

        try:
            llm_data = self._extract_pages(org_id, text)
            merged = self._merge(regex_result, llm_data)
            score, band = agreement_confidence(regex_result, llm_data)
            merged["extraction_confidence"] = score
            merged["confidence_band"] = band
            merged["method"] = "regex+llm"
            ledger = suggest_ledger(str(merged.get("vendor_gstin") or merged.get("vendor_name") or ""))
            if ledger:
                merged["suggested_ledger_id"] = ledger
            merged["review"] = queue_review_draft(org_id, merged)
            return merged
        except Exception:
            return regex_result

    def _extract_pages(self, org_id: str, text: str) -> dict[str, Any]:
        combined: dict[str, Any] = {}
        last_error = ""
        for page in pages_of(text):
            prompt = f"Extract invoice fields from:\n\n{page}"
            if last_error:
                prompt += f"\n\nThe previous JSON failed validation: {last_error}"
            try:
                data = self._llm.generate_json(
                    org_id=org_id,
                    system_prompt=_LLM_SYSTEM,
                    user_prompt=prompt,
                    estimated_tokens=2000,
                )
                validated = validate_fields(data if isinstance(data, dict) else {})
                combined.update(validated.model_dump())
                last_error = ""
            except Exception as exc:
                if not last_error:
                    last_error = str(exc)
                    data = self._llm.generate_json(
                        org_id=org_id,
                        system_prompt=_LLM_SYSTEM,
                        user_prompt=prompt + f"\n\nFix this validation error: {last_error}",
                        estimated_tokens=2000,
                    )
                    validated = validate_fields(data if isinstance(data, dict) else {})
                    combined.update(validated.model_dump())
                    last_error = ""
                else:
                    raise
        return combined

    def _merge(self, regex_result: dict, llm_data: dict) -> dict[str, Any]:
        out = dict(regex_result)
        for key in (
            "invoice_number",
            "vendor_name",
            "vendor_gstin",
            "invoice_date",
            "due_date",
            "taxable_amount",
            "gst_amount",
            "total_amount",
        ):
            llm_val = llm_data.get(key)
            if llm_val is not None and llm_val != "":
                out[key] = llm_val
        llm_conf = float(llm_data.get("confidence") or 0)
        out["extraction_confidence"] = max(
            float(regex_result.get("extraction_confidence") or 0),
            llm_conf,
        )
        out["line_items"] = llm_data.get("line_items") or []
        out["raw_llm"] = llm_data
        return out
