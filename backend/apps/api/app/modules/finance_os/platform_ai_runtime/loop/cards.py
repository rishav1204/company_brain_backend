"""Action card payload, plan hash, and deterministic validators."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][A-Z0-9]Z[A-Z0-9]$")


def _canonical(value: Any) -> Any:
    """JSON round-trips through the browser turn 5000.0 into 5000; hash both the same."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    return value


def plan_hash(payload: dict) -> str:
    raw = json.dumps(_canonical(payload), sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def paise(amount: float) -> int:
    return int(round(float(amount) * 100))


def validate_preview(kind: str, payload: dict) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if kind in {"journal", "voucher"}:
        lines = payload.get("lines") or []
        debit = sum(paise(line.get("debit_amount") or line.get("debit") or 0) for line in lines)
        credit = sum(paise(line.get("credit_amount") or line.get("credit") or 0) for line in lines)
        if not lines or debit != credit or debit == 0:
            errors.append("Debit must equal credit, in paise.")
    if kind == "ap_invoice":
        invoice = float(payload.get("invoice_amount") or 0)
        gst = float(payload.get("gst_amount") or 0)
        total = float(payload.get("total_amount") or 0)
        if abs((invoice + gst) - total) > 0.01:
            errors.append("Lines plus tax must equal the total within 0.01.")
        gstin = str(payload.get("vendor_gstin") or "")
        if gstin and not _GSTIN.match(gstin.upper()):
            errors.append("GSTIN format is not valid.")
        if payload.get("duplicate"):
            errors.append(str(payload.get("duplicate_reason") or "Duplicate invoice."))
        if payload.get("period_lock") == "hard_locked":
            errors.append("The date is in a hard-locked period.")
    if kind == "payment":
        allocations = payload.get("invoice_allocations") or []
        allocated = sum(paise(row.get("amount") or 0) for row in allocations)
        if allocated != paise(payload.get("amount") or 0):
            errors.append("Allocation amounts must sum to the payment.")
    if kind == "note":
        note = float(payload.get("note_amount") or 0)
        outstanding = float(payload.get("outstanding") or 0)
        if note > outstanding + 0.01:
            errors.append("The note total is above the outstanding amount.")
        if payload.get("source_status") not in {"approved", "partially_paid", "paid", None}:
            errors.append("The source invoice must be approved, partially paid, or paid.")
    return errors, warnings


_COMPARE = (
    "vendor_id",
    "customer_id",
    "invoice_number",
    "invoice_date",
    "posting_date",
    "voucher_date",
    "date",
    "total_amount",
    "amount",
    "invoice_amount",
    "gst_amount",
)

_ALIASES = {
    "invoice_number": ("invoice_number", "number", "document_number"),
    "invoice_date": ("invoice_date", "date", "posting_date", "voucher_date"),
    "posting_date": ("posting_date", "invoice_date", "date"),
    "voucher_date": ("voucher_date", "date", "posting_date"),
    "date": ("date", "invoice_date", "posting_date", "voucher_date"),
    "total_amount": ("total_amount", "amount", "grand_total"),
    "amount": ("amount", "total_amount"),
}


def flatten_record(result: Any) -> dict:
    if not isinstance(result, dict):
        return {}
    row = dict(result)
    for key in ("invoice", "journal", "voucher", "item", "result"):
        nested = row.get(key)
        if isinstance(nested, dict):
            merged = dict(nested)
            for name, value in row.items():
                if name not in merged:
                    merged[name] = value
            row = merged
    return row


def _same(left: Any, right: Any) -> bool:
    try:
        return paise(left) == paise(right)
    except (TypeError, ValueError):
        return str(left) == str(right)


def records_match(saved: Any, payload: dict) -> bool:
    """The re-read row must carry the vendor, number, date, total, and accounts from the card."""
    row = flatten_record(saved)
    checked = False
    for key in _COMPARE:
        if payload.get(key) in (None, ""):
            continue
        names = _ALIASES.get(key, (key,))
        found = next((row.get(name) for name in names if row.get(name) not in (None, "")), None)
        if found is None or not _same(payload.get(key), found):
            return False
        checked = True
    payload_lines = payload.get("lines") or []
    saved_lines = row.get("lines") or []
    if payload_lines:
        wanted = {str(line.get("account_id")) for line in payload_lines if line.get("account_id")}
        have = {str(line.get("account_id")) for line in saved_lines if isinstance(line, dict) and line.get("account_id")}
        if wanted and wanted != have:
            return False
        if wanted:
            checked = True
    return checked


def invented_ids(payload: dict, seen_ids: set[str], user_message: str) -> list[str]:
    """Ids on a write must already appear in a tool result or in the user's message."""
    found: list[str] = []
    message = user_message or ""
    for key, value in payload.items():
        if not str(key).endswith("_id"):
            continue
        text = str(value or "")
        if not text or text in seen_ids or text in message:
            continue
        found.append(text)
    return found


def build_card(
    *,
    title: str,
    kind: str,
    payload: dict,
    chips: list[dict] | None = None,
    lines: list[dict] | None = None,
    warnings: list[str] | None = None,
    errors: list[str] | None = None,
    evidence_ids: list[str] | None = None,
    estimated_credits: float = 3,
) -> dict[str, Any]:
    body = {
        "title": title,
        "kind": kind,
        "chips": chips or [],
        "fields": payload,
        "lines": lines or payload.get("lines") or [],
        "warnings": warnings or [],
        "errors": errors or [],
        "evidence_ids": evidence_ids or [],
        "estimated_credits": estimated_credits,
        "actions": ["confirm", "edit", "discard"],
    }
    body["plan_hash"] = plan_hash(
        {"kind": kind, "fields": payload, "lines": body["lines"]}
    )
    return body
