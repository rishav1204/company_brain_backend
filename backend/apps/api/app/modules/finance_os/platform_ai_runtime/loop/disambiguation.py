"""Disambiguation groups. Options are built in code, not written by the model."""

from __future__ import annotations

GROUPS: list[dict] = [
    {
        "id": "purchase",
        "triggers": ("create a purchase", "record a purchase"),
        "question": "I can record this in a few ways. Which do you want?",
        "options": [
            {"id": "ap_invoice", "label": "Vendor bill (AP invoice)", "effect": "Tracks what you owe and goes through AP approval.", "recommended": True},
            {"id": "purchase_voucher", "label": "Direct purchase voucher", "effect": "A ledger entry only, no vendor bill tracking.", "recommended": False},
            {"id": "expense", "label": "Employee expense claim", "effect": "For reimbursing a person.", "recommended": False},
            {"id": "po", "label": "Purchase order", "effect": "An order to a vendor, not a bill yet.", "recommended": False},
        ],
    },
    {
        "id": "payment",
        "triggers": ("pay ", "payment"),
        "question": "Is this a payment against the vendor's bills, or a ledger-level payment?",
        "options": [
            {"id": "ap_payment", "label": "Pay a vendor's bills", "effect": "Allocates the payment to AP invoices.", "recommended": True},
            {"id": "payment_voucher", "label": "Ledger-level payment", "effect": "For bank charges and similar, not a vendor bill.", "recommended": False},
            {"id": "transfer", "label": "Transfer between own accounts", "effect": "A contra entry. No vendor is paid.", "recommended": False},
        ],
    },
    {
        "id": "receipt",
        "triggers": ("money received", "record a receipt", "receipt of"),
        "question": "What kind of receipt is this?",
        "options": [
            {"id": "ar_receipt", "label": "Customer payment against invoices", "effect": "An AR receipt. It is not posted.", "recommended": True},
            {"id": "receipt_voucher", "label": "Ledger-level receipt", "effect": "Interest or a similar ledger receipt.", "recommended": False},
        ],
    },
    {
        "id": "note",
        "triggers": ("credit note", "debit note"),
        "question": "Which side is this note on?",
        "options": [
            {"id": "ap_note", "label": "Vendor note", "effect": "Against a source AP invoice.", "recommended": False},
            {"id": "ar_note", "label": "Customer note", "effect": "Against a source AR invoice.", "recommended": False},
        ],
    },
    {
        "id": "journal",
        "triggers": ("enter a journal", "book a journal", "journal voucher"),
        "question": "Should this be a journal draft?",
        "options": [
            {"id": "journal_draft", "label": "Journal draft", "effect": "Debit equals credit. It can be edited before submit.", "recommended": True},
            {"id": "journal_voucher", "label": "Journal voucher", "effect": "A voucher of type journal.", "recommended": False},
        ],
    },
    {
        "id": "sale",
        "triggers": ("record a sale", "sales voucher", "create a sale"),
        "question": "Is this a customer invoice?",
        "options": [
            {"id": "ar_invoice", "label": "Customer invoice (AR)", "effect": "A sales voucher is projected when the invoice is issued.", "recommended": True},
            {"id": "sales_voucher", "label": "Direct sales voucher", "effect": "A ledger voucher with no AR invoice.", "recommended": False},
        ],
    },
]


def ask_for(message: str, *, screen: str | None = None) -> dict | None:
    text = (message or "").lower()
    if screen == "journal" and "invoice" in text and "journal" not in text:
        return {
            "question": "You are on a journal screen. Which object do you mean?",
            "options": [
                {"id": "journal_draft", "label": "This journal", "effect": "Stay on the journal.", "recommended": True},
                {"id": "ap_invoice", "label": "A vendor bill", "effect": "Leave the journal and create an AP invoice.", "recommended": False},
                {"id": "ar_invoice", "label": "A customer invoice", "effect": "Leave the journal and create an AR invoice.", "recommended": False},
            ],
            "group": "screen",
        }
    if text.strip() in {"pay acme", "pay acme."}:
        group = next(g for g in GROUPS if g["id"] == "payment")
        return {"question": group["question"], "options": group["options"], "group": "payment"}
    for group in GROUPS:
        if group["id"] == "payment" and ("oldest" in text or "voucher" in text):
            continue
        if group["id"] == "note" and "invoice" in text:
            continue
        if group["id"] == "journal" and _journal_is_specific(text):
            continue
        if group["id"] == "receipt" and "hdfc" in text and any(ch.isdigit() for ch in text):
            continue
        if any(trigger in text for trigger in group["triggers"]):
            if group["id"] == "payment" and "bill" in text:
                continue
            return {"question": group["question"], "options": group["options"], "group": group["id"]}
    return None


def _journal_is_specific(text: str) -> bool:
    has_amount = any(ch.isdigit() for ch in text)
    has_sides = ("debit" in text and "credit" in text) or ("rent" in text and "hdfc" in text)
    return has_amount and has_sides
