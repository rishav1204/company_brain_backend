"""Daily close: turn obvious unmatched bank lines into draft adjustments for batch approval.

Runs after matching. Only lines whose narration names a clear category (bank charges, salaries,
utilities, interest) and whose chart of accounts has a fitting account are drafted; everything else
stays unreconciled for a person. Drafts wait for approval (one id or the batch route), unless the org
enabled an auto-post rule for that category and the amount is within its limit (erp.auto_post_rules).

Lines the rules cannot place (no category, or no fitting account) go to the AI classifier through the
reconciliation intelligence port. Its picks become drafts of type "other" marked metadata.ai; they are
never auto-posted. Lines it declines are flagged (metadata.ai_declined_on, ai_declined_count) and retried
after AI_RETRY_DAYS, at most AI_MAX_TRIES times in all.
"""
from __future__ import annotations

import logging

from app.modules.erp.ports.intelligence_registry import intelligence_registry
from app.modules.erp.reconciliation.services.adjustment_service import adjustment_service
from app.services.db import get_db_conn, set_rls_org

logger = logging.getLogger(__name__)

# category -> (bank direction, account type, name fragments in order of preference)
CATEGORY_ACCOUNTS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "bank_charge": ("debit", "expense", ("bank charge", "bank fee", "finance cost")),
    "payroll": ("debit", "expense", ("salar", "wage", "payroll")),
    "utilities": ("debit", "expense", ("utilit", "power", "electric")),
    "interest": ("credit", "revenue", ("interest income", "interest")),
}

AI_RETRY_DAYS = 7
AI_MAX_TRIES = 3

_CANDIDATES_SQL = """
SELECT t.id::text, t.bank_account_id::text, t.amount, t.transaction_type, t.description,
       b.company_id::text AS company_id,
       -- a declined line is retried weekly, at most AI_MAX_TRIES times in all (past postings and accounts change)
       (t.metadata ? 'ai_declined_on' AND (
          coalesce((t.metadata->>'ai_declined_count')::int, 1) >= %(max_tries)s
          OR (t.metadata->>'ai_declined_on')::date > CURRENT_DATE - %(retry_days)s)) AS ai_declined
FROM erp.bank_transactions t
JOIN erp.bank_accounts b ON b.id = t.bank_account_id AND b.org_id = t.org_id
WHERE t.org_id = %(org)s::uuid
  AND t.reconciliation_status = 'unreconciled'
  AND b.ledger_account_id IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM erp.reconciliation_adjustments a
    WHERE a.org_id = t.org_id AND a.bank_transaction_id = t.id AND a.status <> 'rejected'
  )
ORDER BY t.transaction_date
LIMIT %(limit)s
"""

_ACCOUNTS_SQL = """
SELECT id::text, company_id::text AS company_id, lower(account_name) AS name, account_type,
       account_code AS code
FROM erp.chart_of_accounts
WHERE org_id = %s::uuid AND COALESCE(is_active, true) AND COALESCE(is_postable, true)
ORDER BY account_code
"""


def pick_account(accounts: list[dict], category: str, company_id: str | None) -> str | None:
    _, account_type, fragments = CATEGORY_ACCOUNTS[category]
    usable = [a for a in accounts if a["account_type"] == account_type and a["company_id"] in (None, company_id)]
    for fragment in fragments:
        for account in usable:
            if fragment in account["name"]:
                return account["id"]
    return None


def draft_unmatched_lines(org_id: str, *, limit: int = 200) -> dict:
    with get_db_conn() as conn:
        set_rls_org(conn, org_id)
        lines = conn.execute(
            _CANDIDATES_SQL, {"org": org_id, "limit": limit, "max_tries": AI_MAX_TRIES, "retry_days": AI_RETRY_DAYS}
        ).fetchall()
        accounts = conn.execute(_ACCOUNTS_SQL, (org_id,)).fetchall() if lines else []

    classify = intelligence_registry.reconciliation().classify_narration
    rules = _active_rules(org_id) if lines else {}
    drafted, skipped, auto_posted, auto_failed = [], 0, 0, []
    for_ai: list[dict] = []
    for line in lines:
        category = classify(line["description"] or "")
        rule = CATEGORY_ACCOUNTS.get(category)
        if not rule or rule[0] != line["transaction_type"]:
            skipped += 1
            if category in AI_CATEGORIES and not line.get("ai_declined"):
                for_ai.append(line)
            continue
        account_id = pick_account(accounts, category, line["company_id"])
        if not account_id:
            skipped += 1
            if not line.get("ai_declined"):
                for_ai.append(line)
            continue
        amount = abs(float(line["amount"]))
        post_rule = rules.get(category)
        auto = post_rule if post_rule and amount <= post_rule["max_amount"] else None
        metadata = {"source": "daily_close", "direction": "inflow" if rule_dir(category) == "credit" else "outflow"}
        if auto:
            metadata["auto_rule"] = {"max_amount": auto["max_amount"], "owner_user_id": auto["owner_user_id"]}
        row = adjustment_service.create(
            org_id,
            bank_transaction_id=line["id"],
            reconciliation_id=None,
            adjustment_type=category,
            amount=amount,
            expense_account_id=account_id,
            bank_account_id=line["bank_account_id"],
            description=line["description"],
            created_by=None,
            metadata=metadata,
        )
        drafted.append(row.get("id"))
        if auto:
            try:
                adjustment_service.approve_with_policy(
                    org_id, adjustment_id=row["id"], actor_id=auto["owner_user_id"], roles=auto["roles"]
                )
                auto_posted += 1
            except Exception as exc:  # period locked, policy said no, ...: it stays a draft for a person
                auto_failed.append({"adjustment_id": row.get("id"), "reason": str(exc)[:200]})
    ai_drafted = _draft_with_ai(org_id, for_ai, accounts) if for_ai else []
    drafted.extend(ai_drafted)
    skipped -= len(ai_drafted)
    return {
        "drafted": len(drafted),
        "ai_drafted": len(ai_drafted),
        "auto_posted": auto_posted,
        "auto_post_failed": auto_failed,
        "left_for_review": skipped,
        "adjustment_ids": drafted,
    }


# Keyword categories the AI may try. bank_transfer (NEFT/RTGS/IMPS to or from a party) and tax are left
# to matching and people: they belong against invoices or returns, not an expense account.
AI_CATEGORIES = {"general", "bank_charge", "utilities", "payroll", "interest"}

_PAST_POSTINGS_SQL = """
SELECT a.metadata->>'description' AS narration, c.account_code AS account_code, c.account_name AS account
FROM erp.reconciliation_adjustments a
JOIN erp.chart_of_accounts c ON c.id = a.expense_account_id AND c.org_id = a.org_id
WHERE a.org_id = %s::uuid AND a.status = 'posted' AND coalesce(a.metadata->>'description', '') <> ''
ORDER BY a.approved_at DESC NULLS LAST
LIMIT 40
"""


def _draft_with_ai(org_id: str, lines: list[dict], accounts: list[dict]) -> list[str]:
    """One classifier call per company (each company has its own accounts). Returns created adjustment ids."""
    with get_db_conn() as conn:
        set_rls_org(conn, org_id)
        past = [dict(r) for r in conn.execute(_PAST_POSTINGS_SQL, (org_id,)).fetchall()]
    port = intelligence_registry.reconciliation()
    created: list[str] = []
    declined: list[str] = []
    by_company: dict[str | None, list[dict]] = {}
    for line in lines:
        by_company.setdefault(line["company_id"], []).append(line)
    for company_id, group in by_company.items():
        usable = [a for a in accounts if a["company_id"] in (None, company_id)]
        try:
            picks = {p["line_id"]: p for p in port.suggest_accounts(org_id, group, usable, past)}
        except Exception:
            # AI off, budget spent, provider down: nothing decided, the lines are tried again tomorrow
            logger.warning("bank line AI unavailable for org %s", org_id, exc_info=True)
            continue
        for line in group:
            pick = picks.get(line["id"])
            if not pick:
                declined.append(line["id"])
                continue
            direction = "inflow" if line["transaction_type"] == "credit" else "outflow"
            try:
                row = adjustment_service.create(
                    org_id,
                    bank_transaction_id=line["id"],
                    reconciliation_id=None,
                    adjustment_type="other",
                    amount=abs(float(line["amount"])),
                    expense_account_id=pick["account_id"],
                    bank_account_id=line["bank_account_id"],
                    description=line["description"],
                    created_by=None,
                    metadata={
                        "source": "daily_close",
                        "direction": direction,
                        "ai": {"confidence": pick["confidence"], "reason": pick["reason"], "account_code": pick["account_code"]},
                    },
                )
            except Exception:  # one bad line must not stop the rest; it stays undrafted for a person
                logger.warning("AI draft for bank line %s failed", line["id"], exc_info=True)
                continue
            created.append(row.get("id"))
    if declined:
        _mark_declined(org_id, declined)
    return created


def _mark_declined(org_id: str, line_ids: list[str]) -> None:
    with get_db_conn() as conn:
        set_rls_org(conn, org_id)
        conn.execute(
            """
            UPDATE erp.bank_transactions
            SET metadata = coalesce(metadata, '{}'::jsonb) || jsonb_build_object(
              'ai_declined_on', CURRENT_DATE::text,
              'ai_declined_count', coalesce((metadata->>'ai_declined_count')::int, CASE WHEN metadata ? 'ai_declined_on' THEN 1 ELSE 0 END) + 1)
            WHERE org_id = %s::uuid AND id = ANY(%s::uuid[])
            """,
            (org_id, line_ids),
        )


def rule_dir(category: str) -> str:
    return CATEGORY_ACCOUNTS[category][0]


def _active_rules(org_id: str) -> dict[str, dict]:
    """Enabled auto-post rules whose owner still holds org.admin, with the owner's roles for the policy check."""
    from app.modules.core.iam.services.rbac_service import has_permission, list_role_names
    from app.modules.erp.reconciliation.repositories.auto_post_rule_repository import auto_post_rule_repository

    active = {}
    for category, rule in auto_post_rule_repository.list(org_id).items():
        owner = rule["owner_user_id"]
        if rule["enabled"] and category in CATEGORY_ACCOUNTS and has_permission(org_id, owner, "org.admin"):
            active[category] = {**rule, "roles": list_role_names(org_id, owner)}
    return active
