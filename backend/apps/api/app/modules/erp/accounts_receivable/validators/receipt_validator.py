from __future__ import annotations

PAYMENT_MODES = {"bank_transfer", "upi", "cash", "cheque", "card", "gateway"}
PAYMENT_MODE_ALIASES = {
    "neft": "bank_transfer",
    "rtgs": "bank_transfer",
    "imps": "bank_transfer",
    "bank": "bank_transfer",
    "wire": "bank_transfer",
    "online": "bank_transfer",
    "check": "cheque",
    "dd": "cheque",
    "demand_draft": "cheque",
    "credit_card": "card",
    "debit_card": "card",
}


class ReceiptValidator:
    def normalize_mode(self, mode: str | None) -> str:
        key = str(mode or "").strip().lower().replace(" ", "_").replace("-", "_")
        key = PAYMENT_MODE_ALIASES.get(key, key)
        self.validate_mode(key)
        return key

    def validate_mode(self, mode: str) -> None:
        if mode not in PAYMENT_MODES:
            allowed = ", ".join(sorted(PAYMENT_MODES))
            raise ValueError(f"Invalid payment mode: {mode}. Allowed: {allowed} (NEFT/RTGS/IMPS map to bank_transfer)")

    def ensure_completable(self, status: str) -> None:
        if status not in {"recorded", "processing"}:
            raise ValueError(f"Receipt cannot be completed in status '{status}'")


receipt_validator = ReceiptValidator()