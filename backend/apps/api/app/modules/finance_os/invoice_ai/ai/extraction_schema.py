"""Schema check for invoice extraction. The same OCR text is sent, split by page."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

_GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][A-Z0-9]Z[A-Z0-9]$")


class InvoiceLine(BaseModel):
    description: str = ""
    amount: float | None = None
    gst_rate: float | None = None


class InvoiceFields(BaseModel):
    invoice_number: str | None = None
    vendor_name: str | None = None
    vendor_gstin: str | None = None
    invoice_date: str | None = None
    due_date: str | None = None
    taxable_amount: float | None = None
    gst_amount: float | None = None
    total_amount: float | None = None
    line_items: list[InvoiceLine] = Field(default_factory=list)


def pages_of(text: str, page_chars: int = 4000) -> list[str]:
    raw = text or ""
    if "\f" in raw:
        parts = [part.strip() for part in raw.split("\f")]
    else:
        parts = [raw[index:index + page_chars].strip() for index in range(0, len(raw), page_chars)]
    return [part for part in parts if part]


def validate_fields(data: dict) -> InvoiceFields:
    fields = InvoiceFields.model_validate(data or {})
    gstin = (fields.vendor_gstin or "").upper()
    if gstin and not _GSTIN.match(gstin):
        raise ValueError("GSTIN format is not valid")
    if fields.taxable_amount is not None and fields.gst_amount is not None and fields.total_amount is not None:
        if abs((fields.taxable_amount + fields.gst_amount) - fields.total_amount) > 0.05:
            raise ValueError("Taxable amount plus GST must equal the total")
    return fields


def agreement_confidence(regex_result: dict, model_result: dict) -> tuple[float, str]:
    keys = ("invoice_number", "vendor_gstin", "total_amount")
    comparable = 0
    agreed = 0
    for key in keys:
        left = regex_result.get(key)
        right = model_result.get(key)
        if left in (None, "") or right in (None, ""):
            continue
        comparable += 1
        if str(left).strip().lower() == str(right).strip().lower() or _same_amount(left, right):
            agreed += 1
    score = 0.5 if comparable == 0 else agreed / comparable
    if score >= 0.85:
        band = "high"
    elif score >= 0.70:
        band = "review"
    elif score >= 0.50:
        band = "low"
    else:
        band = "manual"
    return score, band


def _same_amount(left: Any, right: Any) -> bool:
    try:
        return abs(float(left) - float(right)) <= 0.05
    except (TypeError, ValueError):
        return False


def match_vendor(candidates: list[dict], *, gstin: str | None = None, pan: str | None = None, name: str | None = None) -> dict | None:
    gstin_n = (gstin or "").upper()
    pan_n = (pan or gstin_n[2:12] if len(gstin_n) >= 12 else "").upper()
    for row in candidates:
        if gstin_n and str(row.get("gstin") or "").upper() == gstin_n:
            return row
    for row in candidates:
        row_pan = str(row.get("pan") or str(row.get("gstin") or "")[2:12]).upper()
        if pan_n and row_pan == pan_n:
            return row
    needle = (name or "").strip().lower()
    for row in candidates:
        if needle and needle in str(row.get("name") or "").lower():
            return row
    return None


LEARNED_LEDGERS: dict[str, str] = {}
REVIEW_QUEUE: list[dict] = []


def remember_ledger(vendor_key: str, ledger_id: str) -> None:
    LEARNED_LEDGERS[vendor_key] = ledger_id


def suggest_ledger(vendor_key: str) -> str | None:
    return LEARNED_LEDGERS.get(vendor_key)


def queue_review_draft(org_id: str, fields: dict) -> dict:
    row = {"org_id": org_id, "status": "draft", "created_by_ai": True, "fields": fields}
    REVIEW_QUEUE.append(row)
    return row
