from __future__ import annotations

import uuid

from app.modules.core.iam.services.maker_checker_service import MakerCheckerViolation, enforce_maker_checker
from app.modules.erp.accounts_receivable.engine.account_resolver import resolve_receivable_account
from app.modules.erp.accounts_receivable.engine.collection_engine import build_receipt_journal_lines
from app.modules.erp.accounts_receivable.events.ar_events import emit_payment_received
from app.modules.erp.accounts_receivable.repositories.customer_repository import customer_repository
from app.modules.erp.accounts_receivable.repositories.invoice_repository import ar_invoice_repository
from app.modules.erp.accounts_receivable.repositories.receipt_repository import receipt_repository
from app.modules.erp.accounts_receivable.services.ar_realtime_service import ar_realtime_service
from app.modules.erp.accounts_receivable.services.customer_balance_service import customer_balance_service
from app.modules.erp.accounts_receivable.validators.receipt_validator import receipt_validator
from app.modules.erp.journals.services.journal_draft_conn import approve_with_conn, create_draft_with_conn
from app.modules.erp.journals.services.posting_orchestrator import posting_orchestrator
from app.services.db import get_db_conn, set_rls_org
from app.services.logger import log_event


class CollectionService:
    def _receipt_number(self) -> str:
        return "RCT-" + uuid.uuid4().hex[:10].upper()

    @staticmethod
    def _split_bank_account(org_id: str, bank_account_id: str | None) -> tuple[str | None, str | None]:
        """Accept a banking bank-account id or its GL ledger id; return (ledger_id, banking_id).

        ``customer_receipts.bank_account_id`` references the chart of accounts.
        """
        raw = str(bank_account_id or "").strip()
        if not raw:
            return None, None
        from app.modules.erp.banking.repositories.bank_account_repository import bank_account_repository

        bank_row = bank_account_repository.get(org_id, bank_account_id=raw)
        if bank_row:
            ledger = bank_row.get("ledger_account_id")
            if not ledger:
                raise ValueError("The selected bank account has no ledger account mapped")
            return str(ledger), raw
        by_ledger = bank_account_repository.get_by_ledger_account(org_id, ledger_account_id=raw)
        return raw, (str(by_ledger["id"]) if by_ledger else None)

    def record_receipt(
        self,
        org_id: str,
        *,
        customer_id: str,
        receipt_date: str,
        amount: float,
        payment_mode: str,
        bank_account_id: str,
        invoice_allocations: list[dict] | None = None,
        company_id: str | None = None,
        created_by: str | None = None,
        idempotency_key: str | None = None,
        reference: str | None = None,
    ) -> dict:
        invoice_allocations = invoice_allocations or []
        customer = customer_repository.get(org_id, customer_id=customer_id)
        if not customer:
            raise ValueError("Customer not found")
        payment_mode = receipt_validator.normalize_mode(payment_mode)
        if amount <= 0:
            raise ValueError("Receipt amount must be positive")

        if idempotency_key:
            existing = receipt_repository.find_by_idempotency_key(org_id, idempotency_key=idempotency_key)
            if existing:
                return existing

        duplicate = receipt_repository.find_duplicate_record(
            org_id,
            customer_id=customer_id,
            receipt_date=receipt_date,
            amount=amount,
            payment_mode=payment_mode,
        )
        if duplicate:
            raise ValueError(
                f"Duplicate receipt detected (id={duplicate.get('id')}, number={duplicate.get('receipt_number')})"
            )

        ledger_account_id, banking_account_id = self._split_bank_account(org_id, bank_account_id)
        receipt_meta: dict = {"allocations": invoice_allocations}
        if banking_account_id:
            receipt_meta["bank_account_id"] = banking_account_id
        if reference:
            receipt_meta["reference"] = reference
        if idempotency_key:
            receipt_meta["idempotency_key"] = idempotency_key

        receipt = receipt_repository.create(
            org_id,
            customer_id=customer_id,
            receipt_number=self._receipt_number(),
            receipt_date=receipt_date,
            amount=amount,
            payment_mode=payment_mode,
            bank_account_id=ledger_account_id,
            company_id=company_id,
            created_by=created_by,
            metadata=receipt_meta,
        )
        rid = str(receipt["id"])
        for alloc in invoice_allocations:
            receipt_repository.add_allocation(
                org_id, receipt_id=rid, invoice_id=str(alloc["invoice_id"]), amount=float(alloc["amount"])
            )
        self._audit(org_id, receipt_id=rid, action="ar.receipt.recorded", actor_id=created_by)
        return receipt

    def complete_receipt(self, org_id: str, *, receipt_id: str, completed_by: str, auto_post: bool = True) -> dict:
        receipt = receipt_repository.get(org_id, receipt_id=receipt_id)
        if not receipt:
            raise ValueError("Receipt not found")
        receipt_validator.ensure_completable(str(receipt.get("status")))

        try:
            enforce_maker_checker(
                created_by=str(receipt.get("created_by") or ""),
                actor_user_id=completed_by,
                org_id=org_id,
            )
        except MakerCheckerViolation as exc:
            raise ValueError(str(exc)) from exc

        customer = customer_repository.get(org_id, customer_id=str(receipt["customer_id"])) or {}
        receivable_id = resolve_receivable_account(org_id, customer)
        bank_id = str(receipt.get("bank_account_id") or "")
        if bank_id:
            from app.modules.erp.treasury.services.bank_account_service import bank_account_service

            bank_id = bank_account_service.resolve_ledger_account(org_id, bank_account_id=bank_id)
        if not receivable_id or not bank_id:
            raise ValueError("Receivable and bank accounts required")

        amount = float(receipt.get("amount") or 0)
        treasury_bank_id = str(receipt.get("bank_account_id") or "")
        try:
            journal_lines = build_receipt_journal_lines(
                bank_account_id=bank_id, receivable_account_id=receivable_id, amount=amount
            )
            post_result = None
            jid = None
            journal = None

            with get_db_conn() as conn:
                set_rls_org(conn, org_id)
                receipt_repository.set_status_conn(
                    conn, org_id, receipt_id=receipt_id, status="processing"
                )
                journal = create_draft_with_conn(
                    conn,
                    org_id,
                    created_by=None,
                    journal_type="receipt",
                    posting_date=str(receipt.get("receipt_date")),
                    description=f"Receipt {receipt.get('receipt_number')}",
                    source_type="ar_receipt",
                    source_id=receipt_id,
                    company_id=receipt.get("company_id"),
                    lines=journal_lines,
                    idempotency_key=f"ar-receipt:{receipt_id}",
                )
                jid = str(journal["journal"]["id"])
                approve_with_conn(conn, org_id, journal_id=jid, approver_id=completed_by)
                if auto_post:
                    post_result = posting_orchestrator.post_journal_with_conn(
                        conn, org_id, journal_id=jid, posted_by=completed_by, defer_side_effects=True
                    )
                receipt_repository.set_status_conn(
                    conn, org_id, receipt_id=receipt_id, status="completed", journal_id=jid
                )
                meta = receipt.get("metadata") if isinstance(receipt.get("metadata"), dict) else {}
                for alloc in meta.get("allocations") or []:
                    ar_invoice_repository.record_receipt_conn(
                        conn,
                        org_id,
                        invoice_id=str(alloc["invoice_id"]),
                        amount=float(alloc["amount"]),
                    )
                from app.modules.erp.treasury.services.bank_transaction_recorder import record_receipt_credit_conn

                record_receipt_credit_conn(
                    conn,
                    org_id,
                    bank_account_id=treasury_bank_id,
                    amount=amount,
                    reference=str(receipt.get("receipt_number") or receipt_id),
                    receipt_date=str(receipt.get("receipt_date") or "")[:10],
                    description=f"AR receipt {receipt.get('receipt_number')}",
                    idempotency_key=f"ar-receipt-tx:{receipt_id}",
                    counterparty_ref=str(receipt.get("customer_id") or ""),
                    source_id=receipt_id,
                )

            if auto_post and journal:
                posting_orchestrator._emit_post_side_effects(
                    org_id,
                    journal_id=jid,
                    journal=journal["journal"],
                    batch_id=str((post_result or {}).get("ledger_batch_id") or ""),
                    posted_by=completed_by,
                )
            customer_balance_service.refresh_customer(org_id, customer_id=str(receipt["customer_id"]))
            emit_payment_received(
                org_id,
                receipt_id=receipt_id,
                amount=amount,
                customer_id=str(receipt["customer_id"]),
                bank_account_id=str(receipt.get("bank_account_id") or ""),
                receipt_date=str(receipt.get("receipt_date") or ""),
                journal_id=jid,
            )
            ar_realtime_service.push_payment_received(org_id, receipt_id=receipt_id, amount=amount)
            self._audit(org_id, receipt_id=receipt_id, action="ar.receipt.completed", actor_id=completed_by)

            try:
                from app.modules.erp.vouchers.services.voucher_projection_service import voucher_projection_service

                voucher_projection_service.project_operational(
                    org_id,
                    voucher_type="receipt",
                    reference_type="ar_receipt",
                    reference_id=receipt_id,
                    source_module="accounts_receivable",
                    journal_id=jid,
                    voucher_date=str(receipt.get("receipt_date")),
                    narration=f"Receipt {receipt.get('receipt_number')}",
                    company_id=receipt.get("company_id"),
                    created_by=completed_by,
                    status="posted" if auto_post else "journal_generated",
                    total_amount=amount,
                )
            except Exception:
                pass

            return {"receipt_id": receipt_id, "status": "completed", "journal_id": jid, "post_result": post_result}
        except Exception as exc:
            receipt_repository.set_status(org_id, receipt_id=receipt_id, status="failed")
            raise ValueError(f"Receipt completion failed: {exc}") from exc

    def list_receipts(self, org_id: str, *, customer_id: str | None = None) -> list[dict]:
        return receipt_repository.list(org_id, customer_id=customer_id)

    def _audit(self, org_id: str, *, receipt_id: str, action: str, actor_id: str | None) -> None:
        try:
            from app.modules.platform.governance.services.audit_service import audit_service

            audit_service.record(
                org_id=org_id,
                actor_type="user",
                actor_id=actor_id or "erp.ar",
                action=action,
                object_ref=f"erp:ar_receipt:{receipt_id}",
                entity_type="ar_receipt",
                entity_id=receipt_id,
                source_service="erp.ar",
            )
        except Exception:
            pass


collection_service = CollectionService()
