"""The morning summary: this month's P&L and cash, overnight job outcomes, and what needs a finance
lead's attention today. Numbers only, no model call."""
from __future__ import annotations

import re

from app.services.db import get_db_conn, set_rls_org

# Roles that receive the summary.
FINANCE_LEADS = ("cfo", "controller", "finance_controller", "finance_admin", "finance_manager", "tenant_admin", "super_admin")

_OPEN_AP = "status IN ('approved', 'partially_paid')"
_OPEN_AR = "status IN ('issued', 'overdue', 'partially_paid')"

_SQL = f"""
SELECT
  (SELECT count(*) FROM erp.ap_invoices WHERE org_id = %(org)s::uuid AND status IN ('pending_review', 'pending_approval')) AS ap_waiting_n,
  (SELECT coalesce(sum(total_amount), 0) FROM erp.ap_invoices WHERE org_id = %(org)s::uuid AND status IN ('pending_review', 'pending_approval')) AS ap_waiting_amt,
  (SELECT count(*) FROM erp.ap_invoices WHERE org_id = %(org)s::uuid AND {_OPEN_AP} AND due_date BETWEEN CURRENT_DATE AND CURRENT_DATE + 7) AS ap_due_n,
  (SELECT coalesce(sum(total_amount - coalesce(paid_amount, 0)), 0) FROM erp.ap_invoices WHERE org_id = %(org)s::uuid AND {_OPEN_AP} AND due_date BETWEEN CURRENT_DATE AND CURRENT_DATE + 7) AS ap_due_amt,
  (SELECT count(*) FROM erp.ap_invoices WHERE org_id = %(org)s::uuid AND {_OPEN_AP} AND due_date < CURRENT_DATE) AS ap_overdue_n,
  (SELECT coalesce(sum(total_amount - coalesce(paid_amount, 0)), 0) FROM erp.ap_invoices WHERE org_id = %(org)s::uuid AND {_OPEN_AP} AND due_date < CURRENT_DATE) AS ap_overdue_amt,
  (SELECT count(*) FROM erp.ar_invoices WHERE org_id = %(org)s::uuid AND {_OPEN_AR} AND due_date < CURRENT_DATE) AS ar_overdue_n,
  (SELECT coalesce(sum(total_amount - coalesce(paid_amount, 0)), 0) FROM erp.ar_invoices WHERE org_id = %(org)s::uuid AND {_OPEN_AR} AND due_date < CURRENT_DATE) AS ar_overdue_amt,
  (SELECT count(*) FROM erp.bank_transactions WHERE org_id = %(org)s::uuid AND reconciliation_status IN ('unreconciled', 'suggested', 'exception')) AS bank_open_n,
  (SELECT count(*) FROM erp.bank_transactions WHERE org_id = %(org)s::uuid AND created_at >= now() - interval '1 day') AS bank_new_n,
  (SELECT count(*) FROM erp.reconciliation_adjustments WHERE org_id = %(org)s::uuid AND status IN ('draft', 'pending_approval')) AS bank_drafts_n,
  (SELECT coalesce(sum(amount), 0) FROM erp.reconciliation_adjustments WHERE org_id = %(org)s::uuid AND status IN ('draft', 'pending_approval')) AS bank_drafts_amt,
  (SELECT count(*) FROM erp.reconciliation_adjustments WHERE org_id = %(org)s::uuid AND status = 'posted' AND metadata ? 'auto_rule' AND approved_at >= now() - interval '1 day') AS bank_auto_n,
  (SELECT coalesce(sum(amount), 0) FROM erp.reconciliation_adjustments WHERE org_id = %(org)s::uuid AND status = 'posted' AND metadata ? 'auto_rule' AND approved_at >= now() - interval '1 day') AS bank_auto_amt,
  (SELECT count(*) FROM erp.journals WHERE org_id = %(org)s::uuid AND journal_status NOT IN ('posted', 'reversed', 'rejected', 'cancelled', 'void')) AS journals_open_n,
  (SELECT coalesce(sum(b.closing_balance) FILTER (WHERE lower(c.account_type) = 'revenue'), 0)
     FROM erp.account_balances b
     JOIN erp.chart_of_accounts c ON c.id = b.account_id AND c.org_id = b.org_id
     JOIN erp.fiscal_periods p ON p.id = b.fiscal_period_id AND p.org_id = b.org_id
     WHERE b.org_id = %(org)s::uuid AND CURRENT_DATE BETWEEN p.start_date AND p.end_date) AS month_revenue,
  (SELECT coalesce(sum(b.closing_balance) FILTER (WHERE lower(c.account_type) = 'expense'), 0)
     FROM erp.account_balances b
     JOIN erp.chart_of_accounts c ON c.id = b.account_id AND c.org_id = b.org_id
     JOIN erp.fiscal_periods p ON p.id = b.fiscal_period_id AND p.org_id = b.org_id
     WHERE b.org_id = %(org)s::uuid AND CURRENT_DATE BETWEEN p.start_date AND p.end_date) AS month_expense,
  (SELECT coalesce(sum(le.debit_amount - le.credit_amount), 0) FROM erp.ledger_entries le
     WHERE le.org_id = %(org)s::uuid AND le.account_id IN (
       SELECT ledger_account_id FROM erp.bank_accounts
       WHERE org_id = %(org)s::uuid AND is_active AND ledger_account_id IS NOT NULL)) AS cash_in_bank,
  (SELECT coalesce(string_agg(job_key, ', ' ORDER BY job_key), '') FROM platform.job_schedules
     WHERE org_id = %(org)s::uuid AND last_status = 'failed' AND last_run_at >= now() - interval '1 day') AS jobs_failed,
  (SELECT count(*) FROM platform.job_schedules
     WHERE org_id = %(org)s::uuid AND last_run_at >= now() - interval '1 day') AS jobs_ran_n,
  (SELECT payload->'figures' FROM notifications.digest_queue
     WHERE org_id = %(org)s::uuid AND digest_type = 'daily_finance_summary' AND created_at < CURRENT_DATE
     ORDER BY created_at DESC LIMIT 1) AS previous
"""


def _inr(amount) -> str:
    """Indian grouping: ₹88,55,508.51 (lakh, crore), not ₹8,855,508.51."""
    value = float(amount or 0)
    whole, frac = f"{abs(value):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    if head:
        head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head) + ","
    return f"{'-' if value < 0 else ''}₹{head}{tail}.{frac}"


def _change(now, previous: dict, key: str) -> str:
    """' (up ₹x since yesterday)' against the last summary; empty on the first day."""
    if key not in previous:
        return ""
    delta = float(now or 0) - float(previous[key] or 0)
    if abs(delta) < 0.005:
        return " (no change since yesterday)"
    return f" ({'up' if delta > 0 else 'down'} {_inr(abs(delta))} since yesterday)"


def build(org_id: str) -> dict:
    with get_db_conn() as conn:
        set_rls_org(conn, org_id)
        with conn.cursor() as cur:
            cur.execute(_SQL, {"org": org_id})
            row = dict(cur.fetchone() or {})
    previous = row.pop("previous", None) or {}
    row["month_profit"] = float(row["month_revenue"] or 0) - float(row["month_expense"] or 0)
    profit_word = "profit" if row["month_profit"] >= 0 else "loss"
    if row["jobs_failed"]:
        jobs_line = f"Overnight jobs that failed: {row['jobs_failed']}. Open Automation to see what went wrong."
    elif row["jobs_ran_n"]:
        jobs_line = f"Overnight jobs: all {row['jobs_ran_n']} completed."
    else:
        jobs_line = "Overnight jobs: none ran in the last day."
    lines = [
        f"This month so far: revenue {_inr(row['month_revenue'])}, expenses {_inr(row['month_expense'])}, "
        f"{profit_word} {_inr(abs(row['month_profit']))}{_change(row['month_profit'], previous, 'month_profit')}",
        f"Cash in bank per your books: {_inr(row['cash_in_bank'])}{_change(row['cash_in_bank'], previous, 'cash_in_bank')}",
        jobs_line,
        f"AP bills waiting for review or approval: {row['ap_waiting_n']} ({_inr(row['ap_waiting_amt'])})",
        f"AP due in the next 7 days: {row['ap_due_n']} ({_inr(row['ap_due_amt'])})",
        f"AP overdue: {row['ap_overdue_n']} ({_inr(row['ap_overdue_amt'])})",
        f"AR overdue: {row['ar_overdue_n']} ({_inr(row['ar_overdue_amt'])})",
        f"Bank lines not reconciled: {row['bank_open_n']} ({row['bank_new_n']} new since yesterday)",
        f"Bank entries drafted and waiting for your approval: {row['bank_drafts_n']} ({_inr(row['bank_drafts_amt'])})",
        f"Bank entries posted automatically by your rules since yesterday: {row['bank_auto_n']} ({_inr(row['bank_auto_amt'])})",
        f"Journals not yet posted: {row['journals_open_n']}",
    ]
    return {"figures": {k: str(v) for k, v in row.items()}, "text": "\n".join(lines)}


def queue_for_finance_leads(org_id: str) -> int:
    """Queue today's summary for every finance lead. Runs from the once-a-day digest job."""
    from app.modules.platform.notifications.services.digest_service import digest_service

    summary = build(org_id)
    with get_db_conn() as conn:
        set_rls_org(conn, org_id)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT ur.user_id::text AS user_id
                FROM core.user_roles ur JOIN core.roles r ON r.id = ur.role_id
                WHERE ur.org_id = %s::uuid AND lower(r.name) = ANY(%s)
                """,
                (org_id, list(FINANCE_LEADS)),
            )
            users = [row["user_id"] for row in cur.fetchall() or []]
    for user_id in users:
        digest_service.queue_item(org_id, user_id, "daily_finance_summary", summary)
    return len(users)
