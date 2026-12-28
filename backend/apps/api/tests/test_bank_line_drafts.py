from __future__ import annotations

from app.modules.erp.reconciliation.services import bank_line_drafts
from app.modules.erp.reconciliation.services.bank_line_drafts import draft_unmatched_lines, pick_account
from app.modules.finance_os.domain_intelligence.reconciliation.transaction_classifier import classify_narration

ACCOUNTS = [
    {"id": "ops", "company_id": None, "name": "operating expenses", "account_type": "expense"},
    {"id": "sal", "company_id": None, "name": "salaries and wages", "account_type": "expense"},
    {"id": "pow", "company_id": None, "name": "power and utilities", "account_type": "expense"},
    {"id": "int", "company_id": None, "name": "interest income", "account_type": "revenue"},
    {"id": "other-co", "company_id": "c2", "name": "bank charges", "account_type": "expense"},
]


def test_new_categories() -> None:
    assert classify_narration("MSEDCL POWER BILL DEC26") == "utilities"
    assert classify_narration("INT CREDIT DEC26") == "interest"
    assert classify_narration("BANK CHARGES GST") == "bank_charge"
    assert classify_narration("SALARY BATCH DEC26") == "payroll"
    assert classify_narration("NEFT/V-TV24/INV 63") == "bank_transfer"


def test_pick_account_respects_type_and_company() -> None:
    assert pick_account(ACCOUNTS, "payroll", "c1") == "sal"
    assert pick_account(ACCOUNTS, "utilities", "c1") == "pow"
    assert pick_account(ACCOUNTS, "interest", "c1") == "int"
    assert pick_account(ACCOUNTS, "bank_charge", "c1") is None  # c2's account is not ours, and no guessing
    assert pick_account(ACCOUNTS, "bank_charge", "c2") == "other-co"


class _Conn:
    def __init__(self, lines):
        self.lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        rows = self.lines if "bank_transactions" in sql else ACCOUNTS

        class R:
            def fetchall(self_inner):
                return rows

        return R()


def test_drafts_only_clear_lines(monkeypatch) -> None:
    lines = [
        {"id": "t1", "bank_account_id": "b", "amount": -500, "transaction_type": "debit", "description": "SALARY BATCH", "company_id": "c1"},
        {"id": "t2", "bank_account_id": "b", "amount": 90, "transaction_type": "credit", "description": "INT CREDIT", "company_id": "c1"},
        {"id": "t3", "bank_account_id": "b", "amount": 70, "transaction_type": "debit", "description": "NEFT to ACME", "company_id": "c1"},
        {"id": "t4", "bank_account_id": "b", "amount": 70, "transaction_type": "credit", "description": "SALARY REVERSAL", "company_id": "c1"},
        {"id": "t5", "bank_account_id": "b", "amount": 10, "transaction_type": "debit", "description": "BANK CHARGES", "company_id": "c1"},
    ]
    created = []
    monkeypatch.setattr(bank_line_drafts, "get_db_conn", lambda: _Conn(lines))
    monkeypatch.setattr(bank_line_drafts, "set_rls_org", lambda conn, org: None)

    class Rec:
        def classify_narration(self, text):
            return classify_narration(text)

    monkeypatch.setattr(bank_line_drafts.intelligence_registry, "reconciliation", lambda: Rec())
    monkeypatch.setattr(
        bank_line_drafts.adjustment_service, "create", lambda org, **kw: created.append(kw) or {"id": kw["bank_transaction_id"]}
    )
    monkeypatch.setattr(bank_line_drafts, "_active_rules", lambda org: {})
    out = draft_unmatched_lines("org")
    assert out["drafted"] == 2 and out["left_for_review"] == 3 and out["auto_posted"] == 0
    by_line = {c["bank_transaction_id"]: c for c in created}
    assert by_line["t1"]["expense_account_id"] == "sal" and by_line["t1"]["amount"] == 500
    assert by_line["t1"]["metadata"]["direction"] == "outflow"
    assert by_line["t2"]["expense_account_id"] == "int" and by_line["t2"]["metadata"]["direction"] == "inflow"


def _wire(monkeypatch, lines, rules, approve):
    created = []
    monkeypatch.setattr(bank_line_drafts, "get_db_conn", lambda: _Conn(lines))
    monkeypatch.setattr(bank_line_drafts, "set_rls_org", lambda conn, org: None)

    class Rec:
        def classify_narration(self, text):
            return classify_narration(text)

    monkeypatch.setattr(bank_line_drafts.intelligence_registry, "reconciliation", lambda: Rec())
    monkeypatch.setattr(bank_line_drafts, "_active_rules", lambda org: rules)
    monkeypatch.setattr(
        bank_line_drafts.adjustment_service, "create", lambda org, **kw: created.append(kw) or {"id": kw["bank_transaction_id"]}
    )
    monkeypatch.setattr(bank_line_drafts.adjustment_service, "approve_with_policy", approve)
    return created


def test_auto_post_only_within_the_rule_limit(monkeypatch) -> None:
    lines = [
        {"id": "small", "bank_account_id": "b", "amount": 40000, "transaction_type": "debit", "description": "SALARY A", "company_id": "c1"},
        {"id": "big", "bank_account_id": "b", "amount": 90000, "transaction_type": "debit", "description": "SALARY B", "company_id": "c1"},
        {"id": "power", "bank_account_id": "b", "amount": 100, "transaction_type": "debit", "description": "POWER BILL", "company_id": "c1"},
    ]
    approved = []
    rules = {"payroll": {"max_amount": 50000.0, "owner_user_id": "admin-1", "roles": ["tenant_admin"]}}
    created = _wire(monkeypatch, lines, rules, lambda org, **kw: approved.append(kw) or {})
    out = draft_unmatched_lines("org")
    assert out["drafted"] == 3 and out["auto_posted"] == 1
    assert approved == [{"adjustment_id": "small", "actor_id": "admin-1", "roles": ["tenant_admin"]}]
    meta = {c["bank_transaction_id"]: c["metadata"] for c in created}
    assert meta["small"]["auto_rule"]["owner_user_id"] == "admin-1"
    assert "auto_rule" not in meta["big"] and "auto_rule" not in meta["power"]  # over limit / no rule: wait for a person


def test_failed_auto_post_stays_a_draft(monkeypatch) -> None:
    lines = [{"id": "s", "bank_account_id": "b", "amount": 10, "transaction_type": "debit", "description": "SALARY", "company_id": "c1"}]

    def deny(org, **kw):
        raise ValueError("Fiscal period is locked")

    _wire(monkeypatch, lines, {"payroll": {"max_amount": 100.0, "owner_user_id": "a", "roles": []}}, deny)
    out = draft_unmatched_lines("org")
    assert out["drafted"] == 1 and out["auto_posted"] == 0
    assert out["auto_post_failed"][0]["reason"] == "Fiscal period is locked"
