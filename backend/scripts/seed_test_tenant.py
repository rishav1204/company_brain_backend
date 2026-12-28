"""Seed a large, multi-company test tenant ("Flora Test Manufacturing") for end-to-end and AI testing.

On top of the hand-made demo scenarios (reused from seed_demo_tenant.py for a separate org), it adds:
  - a second company (Pune) whose fiscal locks differ from the first, for company-scoped period tests
  - a prior fiscal year, all hard-locked; this year Apr-Sep hard-locked, Oct-Nov soft-locked
  - 40 vendors, 40 customers, about 300 AP and 300 AR invoices aged across 15 months
  - 3 bank accounts with about 400 lines (old ones matched, recent ones open)
  - fixed assets, accruals (some due for reversal), recurring journal templates
  - about 150 monthly journals posted through the real GL posting path, so the
    ledger, account balances, P&L and balance sheet have real numbers
and prints how many rows the org has in every table.

Run from backend/apps/api (it imports the app to post journals):
    PYTHONPATH=. .venv/Scripts/python.exe ../../scripts/seed_test_tenant.py

Login: test.admin@flora.test / Test@Tenant1 (also test.ap@, test.ar@, test.auditor@)
Re-running is safe: rows use fixed ids and upserts, and posted journals are skipped.
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seed_demo_tenant as demo  # noqa: E402

ORG_ID = "44444444-4444-4444-8444-444444444444"
COMPANY2_ID = "c4440001-0001-4001-8001-000000000002"
BRANCH2_ID = "d4440001-0001-4001-8001-000000000002"
AUDITOR_USER_ID = "a4440001-0001-4001-8001-000000000004"
PASSWORD = "Test@Tenant1"
TODAY = date.today()
RNG = random.Random(7)  # same data on every run


def _uid(suffix: str) -> str:
    return f"e4440001-0001-4001-8001-{hashlib.md5(suffix.encode()).hexdigest()[:12]}"


def _point_demo_module_at_test_org() -> None:
    """The demo seed functions read these module globals when they run."""
    demo._uid = _uid
    demo.ORG_ID = ORG_ID
    demo.COMPANY_ID = "c4440001-0001-4001-8001-000000000001"
    demo.BRANCH_ID = "d4440001-0001-4001-8001-000000000001"
    demo.ADMIN_USER_ID = "a4440001-0001-4001-8001-000000000001"
    demo.AP_USER_ID = "a4440001-0001-4001-8001-000000000002"
    demo.AR_USER_ID = "a4440001-0001-4001-8001-000000000003"
    demo.DEFAULT_EMAIL, demo.AP_EMAIL, demo.AR_EMAIL = "test.admin@flora.test", "test.ap@flora.test", "test.ar@flora.test"
    demo.ORG_NAME = demo.COMPANY_NAME = "Flora Test Manufacturing Pvt Ltd"
    demo.ORG_SLUG = "flora-test-manufacturing"
    demo.GSTIN, demo.PAN = "27AAFCF5678K1Z3", "AAFCF5678K"
    demo.FY_ID = _uid("fy:current:c1")
    demo.ROLE_IDS = {name: f"b4440001-0001-4001-8001-{i:012x}" for i, name in enumerate(demo.ROLE_IDS, start=1)}
    demo.VENDOR_IDS = {k: _uid(f"vendor:{k.lower()}") for k in demo.VENDOR_IDS}
    demo.CUSTOMER_IDS = {k: _uid(f"customer:{k.lower()}") for k in demo.CUSTOMER_IDS}
    demo.GROUP_IDS = {k: _uid(f"grp:{k}") for k in demo.GROUP_IDS}
    demo.ACCT = {k: _uid(f"acct:{k}") for k in demo.ACCT}
    demo.BANK_ID = _uid("bank:hdfc-ops")
    demo.BANK_LEDGER = demo.ACCT["bank"]
    demo.PO_IDS = {k: _uid(f"po:{k.lower()}") for k in demo.PO_IDS}
    demo.AP_INV = {k: _uid(f"ap:{k.lower()}") for k in demo.AP_INV}


EXTRA_ACCOUNTS = [  # key, code, name, type, group
    ("salaries", "5300", "Salaries and Wages", "expense", "expense"),
    ("rent", "5400", "Rent", "expense", "expense"),
    ("depreciation", "5500", "Depreciation Expense", "expense", "expense"),
    ("utilities", "5600", "Power and Utilities", "expense", "expense"),
    ("interest_income", "4100", "Interest Income", "revenue", "revenue"),
    ("fixed_assets", "1500", "Plant and Machinery", "asset", "assets"),
    ("accum_dep", "1510", "Accumulated Depreciation", "asset", "assets"),
    ("accrued", "2200", "Accrued Expenses", "liability", "liabilities"),
    ("bank_icici", "1020", "ICICI Collections Bank", "asset", "assets"),
    ("bank_sbi", "1030", "SBI Payroll Bank", "asset", "assets"),
]
VENDOR_WORDS = ["Shree", "Ganesh", "Bharat", "Sai", "Om", "Laxmi", "Apex", "Vertex", "Sunrise", "Metro"]
VENDOR_KINDS = ["Steel", "Polymers", "Logistics", "Packaging", "Engineering", "Chemicals", "Electricals", "Castings"]
CUSTOMER_WORDS = ["Prime", "Global", "Unity", "Royal", "Star", "Green", "Blue", "Silver"]
CUSTOMER_KINDS = ["Retail", "Motors", "Foods", "Pharma", "Textiles", "Infra", "Agro", "Exports"]


def _months_back(n: int) -> list[date]:
    first = TODAY.replace(day=1)
    out = []
    for _ in range(n):
        out.append(first)
        first = (first - timedelta(days=1)).replace(day=1)
    return list(reversed(out))


def _month_end(d: date) -> date:
    return ((d.replace(day=28) + timedelta(days=4)).replace(day=1)) - timedelta(days=1)


def _gstin(state: str, seed: str) -> str:
    h = hashlib.md5(seed.encode()).hexdigest().upper()
    letters = "".join(c for c in h if c.isalpha())[:5].ljust(5, "A")
    digits = "".join(c for c in h if c.isdigit())[:4].ljust(4, "1")
    return f"{state}{letters}{digits}{letters[0]}1Z{h[-1]}"


# ---------------------------------------------------------------------------
# Phase 1: master data and documents (one transaction)
# ---------------------------------------------------------------------------


def seed_second_company_and_users(cur) -> None:
    cur.execute(
        """
        INSERT INTO core.companies (id, org_id, legal_name, gstin, pan, base_currency, financial_year_start, status)
        VALUES (%s::uuid, %s::uuid, 'Flora Test Manufacturing - Pune Unit', %s, %s, 'INR', '2026-04-01'::date, 'active')
        ON CONFLICT (id) DO UPDATE SET status = 'active', updated_at = NOW()
        """,
        (COMPANY2_ID, ORG_ID, "27AAFCF5678K2Z2", demo.PAN),
    )
    cur.execute(
        """
        INSERT INTO core.branches (id, company_id, org_id, branch_code, branch_name, state_code, address)
        VALUES (%s::uuid, %s::uuid, %s::uuid, 'PUNE', 'Pune Plant', '27', %s::jsonb)
        ON CONFLICT (id) DO UPDATE SET branch_name = EXCLUDED.branch_name, updated_at = NOW()
        """,
        (BRANCH2_ID, COMPANY2_ID, ORG_ID, json.dumps({"city": "Pune", "line1": "Plot 12 Chakan MIDC", "pincode": "410501"})),
    )
    # A read-only auditor, for permission tests.
    from argon2 import PasswordHasher

    cur.execute(
        """
        INSERT INTO core.users (id, org_id, email, display_name, status, password_hash, mfa_enabled)
        VALUES (%s::uuid, %s::uuid, 'test.auditor@flora.test', 'Flora Test Auditor', 'active', %s, FALSE)
        ON CONFLICT (id) DO UPDATE SET status = 'active', password_hash = EXCLUDED.password_hash, updated_at = NOW()
        """,
        (AUDITOR_USER_ID, ORG_ID, PasswordHasher().hash(PASSWORD)),
    )
    cur.execute(
        """
        INSERT INTO core.user_roles (org_id, user_id, role_id, company_id, branch_id)
        VALUES (%s::uuid, %s::uuid, %s::uuid, %s::uuid, %s::uuid)
        ON CONFLICT (user_id, role_id) DO NOTHING
        """,
        (ORG_ID, AUDITOR_USER_ID, demo.ROLE_IDS["auditor"], demo.COMPANY_ID, demo.BRANCH_ID),
    )


def seed_extra_accounts(cur) -> None:
    for key, code, name, atype, group in EXTRA_ACCOUNTS:
        demo.ACCT[key] = _uid(f"acct:{key}")
        cur.execute(
            """
            INSERT INTO erp.chart_of_accounts (id, org_id, company_id, account_code, account_name, account_type, group_id, is_postable, is_active)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, %s::uuid, TRUE, TRUE)
            ON CONFLICT (id) DO UPDATE SET account_name = EXCLUDED.account_name, is_active = TRUE, updated_at = NOW()
            """,
            (demo.ACCT[key], ORG_ID, demo.COMPANY_ID, code, name, atype, demo.GROUP_IDS[group]),
        )


def _fiscal_year(cur, *, company_id: str, start: date, code: str, current: bool) -> list[tuple[str, date, date]]:
    fy_id = _uid(f"fy:{code}")
    cur.execute(
        """
        INSERT INTO erp.fiscal_years (id, org_id, company_id, fiscal_year_code, start_date, end_date, status, is_current)
        VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s::date, %s::date, 'open', %s)
        ON CONFLICT (org_id, fiscal_year_code) DO UPDATE SET updated_at = NOW()
        RETURNING id::text
        """,
        (fy_id, ORG_ID, company_id, code, start, date(start.year + 1, 3, 31), current),
    )
    fy_id = cur.fetchone()[0]
    periods, cursor = [], start
    for n in range(1, 13):
        end = _month_end(cursor)
        pid = _uid(f"fp:{code}:{n:02d}")
        # Opened here; locks are applied after the journals are posted.
        cur.execute(
            """
            INSERT INTO erp.fiscal_periods (id, org_id, company_id, period_name, start_date, end_date, status, is_locked, fiscal_year_id, period_number, lock_status)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s::date, %s::date, 'open', FALSE, %s::uuid, %s, 'open')
            ON CONFLICT (id) DO UPDATE SET status = 'open', is_locked = FALSE, lock_status = 'open'
            """,
            (pid, ORG_ID, company_id, cursor.strftime("%b %Y"), cursor, end, fy_id, n),
        )
        periods.append((pid, cursor, end))
        cursor = end + timedelta(days=1)
    return periods


def seed_fiscal_years(cur) -> dict[str, list]:
    this_start = date(TODAY.year if TODAY.month >= 4 else TODAY.year - 1, 4, 1)
    prior_start = date(this_start.year - 1, 4, 1)
    tag = lambda s: f"FY{s.year}-{str(s.year + 1)[-2:]}"  # noqa: E731
    return {
        "c1_prior": _fiscal_year(cur, company_id=demo.COMPANY_ID, start=prior_start, code=tag(prior_start), current=False),
        "c2_current": _fiscal_year(cur, company_id=COMPANY2_ID, start=this_start, code=f"{tag(this_start)}-PUNE", current=False),
    }


def seed_parties(cur) -> tuple[list[str], list[str]]:
    vendor_keys, customer_keys = [], []
    for i in range(40):
        key = f"TV{i:02d}"
        name = f"{VENDOR_WORDS[i % 10]} {VENDOR_KINDS[i % 8]} {'Pvt Ltd' if i % 3 else 'LLP'}"
        state = ["27", "29", "24", "33"][i % 4]
        demo.VENDOR_IDS[key] = _uid(f"vendor:{key}")
        cur.execute(
            """
            INSERT INTO erp.vendors (id, org_id, company_id, vendor_code, vendor_name, gstin, pan, email, payment_terms_days, status, payable_account_id, created_by)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, %s, %s::uuid, %s::uuid)
            ON CONFLICT (id) DO UPDATE SET vendor_name = EXCLUDED.vendor_name, updated_at = NOW()
            """,
            (
                demo.VENDOR_IDS[key], ORG_ID, COMPANY2_ID if i % 5 == 0 else demo.COMPANY_ID, f"V-{key}", name,
                None if i % 9 == 0 else _gstin(state, key), None, f"accounts@{key.lower()}.example",
                RNG.choice([15, 30, 45, 60]), "inactive" if i == 39 else "active", demo.ACCT["ap"], demo.ADMIN_USER_ID,
            ),
        )
        vendor_keys.append(key)
    for i in range(40):
        key = f"TC{i:02d}"
        name = f"{CUSTOMER_WORDS[i % 8]} {CUSTOMER_KINDS[(i * 3) % 8]} {'Ltd' if i % 2 else 'Pvt Ltd'}"
        demo.CUSTOMER_IDS[key] = _uid(f"customer:{key}")
        cur.execute(
            """
            INSERT INTO erp.customers (id, org_id, company_id, customer_code, customer_name, customer_type, gstin, credit_limit, payment_terms_days, receivable_account_id, revenue_account_id, status, created_by)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, %s::uuid, %s::uuid, 'active', %s::uuid)
            ON CONFLICT (id) DO UPDATE SET customer_name = EXCLUDED.customer_name, updated_at = NOW()
            """,
            (
                demo.CUSTOMER_IDS[key], ORG_ID, demo.COMPANY_ID, f"C-{key}", name,
                ["corporate", "retail", "government", "corporate"][i % 4], _gstin(["27", "29"][i % 2], key),
                RNG.choice([500000, 1000000, 2500000, 5000000]), RNG.choice([30, 45, 60]),
                demo.ACCT["ar"], demo.ACCT["revenue"], demo.ADMIN_USER_ID,
            ),
        )
        customer_keys.append(key)
    return vendor_keys, customer_keys


def _status_for_age(age: int, open_statuses: list[tuple[str, float]]) -> str:
    roll, acc = RNG.random(), 0.0
    for status, weight in open_statuses:
        acc += weight
        if roll <= acc:
            return status
    return open_statuses[-1][0]


def seed_ap_volume(cur, vendor_keys: list[str]) -> int:
    count = 0
    for n in range(300):
        vkey = vendor_keys[n % 39]  # the inactive vendor gets no new bills
        age = RNG.randint(0, 450)
        inv_date = TODAY - timedelta(days=age)
        due = inv_date + timedelta(days=RNG.choice([15, 30, 45, 60]))
        if age > 120:
            status = _status_for_age(age, [("paid", 0.9), ("approved", 0.1)])
        elif age > 60:
            status = _status_for_age(age, [("paid", 0.6), ("partially_paid", 0.15), ("approved", 0.25)])
        elif age > 15:
            status = _status_for_age(age, [("approved", 0.5), ("paid", 0.3), ("pending_approval", 0.1), ("partially_paid", 0.1)])
        else:
            status = _status_for_age(age, [("draft", 0.2), ("pending_review", 0.3), ("pending_approval", 0.25), ("approved", 0.25)])
        amount = round(RNG.choice([1, 1, 2, 5, 10, 25]) * RNG.uniform(4000, 40000), 2)
        gst = round(amount * RNG.choice([0.05, 0.12, 0.18, 0.18, 0.28]), 2)
        paid = amount + gst if status == "paid" else round((amount + gst) * 0.4, 2) if status == "partially_paid" else 0
        company = COMPANY2_ID if n % 5 == 0 else demo.COMPANY_ID
        demo.COMPANY_ID, saved = company, demo.COMPANY_ID
        demo.BRANCH_ID, saved_branch = (BRANCH2_ID if company == COMPANY2_ID else demo.BRANCH_ID), demo.BRANCH_ID
        try:
            demo._insert_ap_invoice(
                cur, iid=_uid(f"apv:{n}"), number=f"TB-{2026 - (age > 270)}-{n:04d}", vendor_key=vkey,
                inv_date=inv_date, due_date=due, amount=amount, gst=gst, status=status, paid=paid,
                description=f"{VENDOR_KINDS[n % 8]} supplies batch {n}",
            )
        finally:
            demo.COMPANY_ID, demo.BRANCH_ID = saved, saved_branch
        count += 1
    # Three near-duplicate pairs (same vendor, amount, a day apart) for duplicate detection.
    for p in range(3):
        for side, shift in (("A", 0), ("B", 1)):
            demo._insert_ap_invoice(
                cur, iid=_uid(f"apdup:{p}:{side}"), number=f"TB-DUP-{p}{side}", vendor_key=vendor_keys[p + 3],
                inv_date=TODAY - timedelta(days=9 - shift), due_date=TODAY + timedelta(days=21 + shift),
                amount=48000 + p * 1000, gst=(48000 + p * 1000) * 0.18, status="pending_review",
                checksum=f"testdup-{p}-{side}", description=f"Possible duplicate {side} | group=TEST-DUP-{p}",
            )
            count += 1
    return count


def seed_ar_volume(cur, customer_keys: list[str]) -> int:
    for n in range(300):
        ckey = customer_keys[n % 40]
        age = RNG.randint(0, 450)
        inv_date = TODAY - timedelta(days=age)
        due = inv_date + timedelta(days=RNG.choice([30, 45, 60]))
        if age > 120:
            status = _status_for_age(age, [("paid", 0.85), ("overdue", 0.1), ("written_off", 0.05)])
        elif due < TODAY:
            status = _status_for_age(age, [("paid", 0.5), ("overdue", 0.35), ("partially_paid", 0.15)])
        else:
            status = _status_for_age(age, [("issued", 0.7), ("partially_paid", 0.2), ("draft", 0.1)])
        sub = round(RNG.choice([1, 2, 4, 8, 20]) * RNG.uniform(10000, 60000), 2)
        gst = round(sub * 0.18, 2)
        paid = sub + gst if status == "paid" else round((sub + gst) * 0.5, 2) if status == "partially_paid" else 0
        iid = _uid(f"arv:{n}")
        cur.execute(
            """
            INSERT INTO erp.ar_invoices (id, org_id, company_id, customer_id, invoice_number, invoice_date, due_date,
              subtotal, gst_amount, total_amount, paid_amount, status, created_by, issued_by, metadata)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s::uuid, %s, %s::date, %s::date, %s, %s, %s, %s, %s, %s::uuid, %s::uuid, %s::jsonb)
            ON CONFLICT (org_id, customer_id, invoice_number) DO UPDATE SET status = EXCLUDED.status, paid_amount = EXCLUDED.paid_amount, updated_at = NOW()
            """,
            (
                iid, ORG_ID, demo.COMPANY_ID, demo.CUSTOMER_IDS[ckey], f"TS-{n:04d}", inv_date, due, sub, gst,
                sub + gst, paid, status, demo.ADMIN_USER_ID, None if status == "draft" else demo.ADMIN_USER_ID,
                json.dumps({"seed": "test_tenant"}),
            ),
        )
        real_id = iid
        cur.execute(
            """
            INSERT INTO erp.ar_invoice_lines (id, org_id, invoice_id, line_type, account_id, description, amount, tax_code)
            VALUES (%s::uuid, %s::uuid, %s::uuid, 'revenue', %s::uuid, %s, %s, 'GST18') ON CONFLICT (id) DO NOTHING
            """,
            (_uid(f"arvline:{n}"), ORG_ID, real_id, demo.ACCT["revenue"], f"Finished goods order {n}", sub),
        )
    return 300


def seed_bank_volume(cur) -> int:
    accounts = [
        (demo.BANK_ID, None, None),
        (_uid("bank:icici-coll"), "ICICI Current - Collections", demo.ACCT["bank_icici"]),
        (_uid("bank:sbi-payroll"), "SBI Current - Payroll", demo.ACCT["bank_sbi"]),
    ]
    for bank_id, name, ledger in accounts[1:]:
        cur.execute(
            """
            INSERT INTO erp.bank_accounts (id, org_id, company_id, account_name, bank_name, account_number_encrypted, ifsc_code,
              currency_code, account_type, ledger_account_id, is_active, opening_balance, created_by)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, %s, 'INR', 'current', %s::uuid, TRUE, 1000000.00, %s::uuid)
            ON CONFLICT (id) DO UPDATE SET is_active = TRUE, updated_at = NOW()
            """,
            (bank_id, ORG_ID, demo.COMPANY_ID, name, name.split()[0] + " Bank", f"enc:test-{bank_id[-6:]}",
             f"{name.split()[0].upper()[:4].ljust(4, 'X')}0004321", ledger, demo.ADMIN_USER_ID),
        )
    narrations = [
        ("debit", "NEFT/{v}/INV {n}"), ("credit", "RTGS FROM {c} AGAINST TS-{n}"), ("debit", "SALARY BATCH {m}"),
        ("debit", "RENT {m} PLANT LEASE"), ("debit", "MSEDCL POWER BILL {m}"), ("credit", "INT CREDIT {m}"),
        ("debit", "UPI/{v}/STORES"), ("debit", "BANK CHARGES GST"), ("credit", "IMPS {c} ADVANCE"),
    ]
    for n in range(400):
        bank_id = accounts[n % 3][0]
        age = RNG.randint(0, 270)
        kind, template = narrations[n % len(narrations)]
        text = template.format(v=f"V-TV{n % 39:02d}", c=f"C-TC{n % 40:02d}", n=n, m=(TODAY - timedelta(days=age)).strftime("%b%y").upper())
        if age > 30:
            recon = "matched" if RNG.random() < 0.95 else "exception"
        else:
            recon = RNG.choice(["unreconciled", "unreconciled", "suggested", "matched", "exception", "manual_review"])
        cur.execute(
            """
            INSERT INTO erp.bank_transactions (id, org_id, bank_account_id, transaction_reference, transaction_date, amount,
              transaction_type, description, source, reconciliation_status, import_idempotency_key)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s::date, %s, %s, %s, 'bank_feed', %s, %s)
            ON CONFLICT (id) DO UPDATE SET reconciliation_status = EXCLUDED.reconciliation_status, updated_at = NOW()
            """,
            (_uid(f"btv:{n}"), ORG_ID, bank_id, f"TBNK{n:05d}", TODAY - timedelta(days=age),
             round(RNG.uniform(500, 450000), 2), kind, text, recon, f"test-feed-{n}"),
        )
    return 400


def seed_assets_accruals_recurring(cur) -> None:
    for n, (name, cost, months) in enumerate([
        ("CNC Machine Line 1", 4200000, 120), ("Injection Moulding Press", 2600000, 96), ("Forklift Toyota 3T", 1150000, 60),
        ("Air Compressor 50HP", 640000, 84), ("ERP Server Cluster", 900000, 36), ("Delivery Truck MH12", 1850000, 72),
        ("Office Fit-out Pune", 1200000, 60), ("Solar Rooftop 100kW", 4800000, 300),
    ]):
        accum = round(cost / months * RNG.randint(3, 20), 2)
        cur.execute(
            """
            INSERT INTO erp.assets (id, org_id, company_id, asset_code, asset_name, purchase_date, capitalization_date, cost, salvage_value,
              useful_life_months, depreciation_method, accumulated_depreciation, impairment_amount, book_value, status, workflow_approved,
              fixed_asset_account_id, accumulated_depreciation_account_id, depreciation_expense_account_id, metadata, created_by)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, %s, %s, 0, %s, 'straight_line', %s, 0, %s, 'active', TRUE,
              %s::uuid, %s::uuid, %s::uuid, '{}'::jsonb, %s::uuid)
            ON CONFLICT (id) DO NOTHING
            """,
            (_uid(f"asset:{n}"), ORG_ID, COMPANY2_ID if n % 4 == 0 else demo.COMPANY_ID, f"FA-{n + 1:03d}", name,
             TODAY - timedelta(days=400 - n * 30), TODAY - timedelta(days=390 - n * 30), cost, months, accum, cost - accum,
             demo.ACCT["fixed_assets"], demo.ACCT["accum_dep"], demo.ACCT["depreciation"], demo.ADMIN_USER_ID),
        )
    for n, (kind, amount, accrual_days, reversal_days) in enumerate([
        ("audit_fees", 150000, -40, -9), ("power", 82000, -35, -4), ("bonus", 600000, -20, 11), ("interest", 45000, -5, 26),
    ]):
        cur.execute(
            """
            INSERT INTO erp.accrual_entries (id, org_id, company_id, accrual_type, accrual_date, reversal_date, amount, metadata)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, %s, %s::jsonb) ON CONFLICT (id) DO NOTHING
            """,
            (_uid(f"accrual:{n}"), ORG_ID, demo.COMPANY_ID, kind, TODAY + timedelta(days=accrual_days),
             TODAY + timedelta(days=reversal_days), amount,
             json.dumps({"expense_account_id": demo.ACCT["utilities"], "liability_account_id": demo.ACCT["accrued"]})),
        )
    for n, (name, freq, amount, debit) in enumerate([("Plant lease rent", "monthly", 350000, "rent"), ("Insurance amortisation", "monthly", 40000, "expense_ops")]):
        cur.execute(
            """
            INSERT INTO erp.recurring_journals (id, org_id, company_id, template_name, frequency, next_run_date, is_active, journal_template)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, TRUE, %s::jsonb) ON CONFLICT (id) DO NOTHING
            """,
            (_uid(f"recurring:{n}"), ORG_ID, demo.COMPANY_ID, name, freq, TODAY + timedelta(days=7 + n),
             json.dumps({"journal_type": "general", "company_id": demo.COMPANY_ID, "description": name, "lines": [
                 {"account_id": demo.ACCT[debit], "debit_amount": amount, "credit_amount": 0, "line_description": name},
                 {"account_id": demo.ACCT["bank"], "debit_amount": 0, "credit_amount": amount, "line_description": name},
             ]})),
        )


def seed_month_journals(cur) -> list[str]:
    """Approved journals, one set per month for 21 months; phase 2 posts them through the GL."""
    a = demo.ACCT
    ids: list[str] = []
    cur.execute("SELECT id::text FROM erp.journals WHERE org_id = %s::uuid AND journal_status = 'posted'", (ORG_ID,))
    posted = {row[0] for row in cur.fetchall()}

    def journal(number: str, when: date, description: str, lines: list[tuple[str, float, float]]) -> None:
        jid = _uid(f"tj:{number}")
        if jid in posted:
            return
        # Round each line, then put any leftover paisa on the last line so the journal balances.
        lines = [(acct, round(d, 2), round(c, 2)) for acct, d, c in lines]
        gap = round(sum(d for _, d, _ in lines) - sum(c for _, _, c in lines), 2)
        acct, d, c = lines[-1]
        lines[-1] = (acct, d, round(c + gap, 2)) if c else (acct, round(d - gap, 2), c)
        cur.execute(
            """
            INSERT INTO erp.journals (id, org_id, company_id, journal_number, journal_type, journal_status, posting_date, description,
              source_type, created_by, approved_by)
            VALUES (%s::uuid, %s::uuid, %s::uuid, %s, 'general', 'approved', %s, %s, 'seed', %s::uuid, %s::uuid)
            ON CONFLICT (id) DO NOTHING
            """,
            (jid, ORG_ID, demo.COMPANY_ID, number, when, description, demo.ADMIN_USER_ID, demo.ADMIN_USER_ID),
        )
        for i, (acct, debit, credit) in enumerate(lines, start=1):
            cur.execute(
                """
                INSERT INTO erp.journal_lines (id, org_id, journal_id, account_id, line_description, debit_amount, credit_amount, company_id)
                VALUES (%s::uuid, %s::uuid, %s::uuid, %s::uuid, %s, %s, %s, %s::uuid) ON CONFLICT (id) DO NOTHING
                """,
                (_uid(f"tjl:{number}:{i}"), ORG_ID, jid, a[acct], description, round(debit, 2), round(credit, 2), demo.COMPANY_ID),
            )
        ids.append(jid)

    months = _months_back(21)
    journal("TJ-OPENING", months[0], "Opening balances", [
        ("bank", 12000000, 0), ("fixed_assets", 18000000, 0), ("equity", 0, 30000000),
    ])
    for i, month in enumerate(months):
        tag = month.strftime("%Y%m")
        growth = 1 + i * 0.02
        sales = round(6500000 * growth * RNG.uniform(0.9, 1.1), 2)
        cogs = round(sales * RNG.uniform(0.55, 0.62), 2)
        last_day = min(_month_end(month), TODAY)
        mid = min(month + timedelta(days=14), TODAY)
        journal(f"TJ-{tag}-SALES", mid, f"Sales {month:%b %Y}", [("ar", sales * 1.18, 0), ("revenue", 0, sales), ("gst_output", 0, sales * 0.18)])
        journal(f"TJ-{tag}-PURCH", mid, f"Purchases {month:%b %Y}", [("cogs", cogs, 0), ("gst_input", cogs * 0.18, 0), ("ap", 0, cogs * 1.18)])
        journal(f"TJ-{tag}-PAYROLL", last_day, f"Payroll {month:%b %Y}", [("salaries", 1450000 * growth, 0), ("bank", 0, 1450000 * growth)])
        journal(f"TJ-{tag}-OPEX", last_day, f"Rent and power {month:%b %Y}", [("rent", 350000, 0), ("utilities", 210000 * growth, 0), ("bank", 0, 350000 + 210000 * growth)])
        journal(f"TJ-{tag}-COLLECT", last_day, f"Collections {month:%b %Y}", [("bank", sales * 1.18 * 0.92, 0), ("ar", 0, sales * 1.18 * 0.92)])
        journal(f"TJ-{tag}-PAYVEND", last_day, f"Vendor payments {month:%b %Y}", [("ap", cogs * 1.18 * 0.95, 0), ("bank", 0, cogs * 1.18 * 0.95)])
        journal(f"TJ-{tag}-DEP", last_day, f"Depreciation {month:%b %Y}", [("depreciation", 150000, 0), ("accum_dep", 0, 150000)])
    return ids


# ---------------------------------------------------------------------------
# Phase 2: post through the GL; Phase 3: lock periods
# ---------------------------------------------------------------------------


def post_journals(journal_ids: list[str]) -> tuple[int, list[str]]:
    from app.modules.erp.journals.services.posting_orchestrator import posting_orchestrator
    from app.modules.finance_os.bridges.erp_command_bridge.bootstrap import bootstrap_wave1_boundaries

    bootstrap_wave1_boundaries()  # what app startup does: registers the ports posting calls into

    done = [0]

    def post(jid: str) -> str | None:
        try:
            posting_orchestrator.post_journal(ORG_ID, journal_id=jid, posted_by=demo.ADMIN_USER_ID)
            return None
        except Exception as exc:  # report and keep going: one bad journal should not hide the rest
            return f"{jid}: {exc}"
        finally:
            done[0] += 1
            if done[0] % 10 == 0 or done[0] == len(journal_ids):
                log(f"posted {done[0]}/{len(journal_ids)}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        errors = [e for e in pool.map(post, journal_ids) if e]
    return len(journal_ids) - len(errors), errors


def apply_locks(cur, fy: dict[str, list]) -> None:
    """Prior year hard-locked; this year Apr-Sep hard, Oct-Nov soft (company 1) and Nov hard (company 2)."""
    def lock(pid: str, state: str) -> None:
        cur.execute(
            "UPDATE erp.fiscal_periods SET lock_status = %s, is_locked = %s, status = %s WHERE id = %s::uuid",
            (state, state == "hard_locked", "closed" if state == "hard_locked" else "open", pid),
        )

    for pid, _start, _end in fy["c1_prior"]:
        lock(pid, "hard_locked")
    cur.execute(
        "SELECT id::text, start_date, end_date FROM erp.fiscal_periods WHERE org_id = %s::uuid AND company_id = %s::uuid AND fiscal_year_id = %s::uuid",
        (ORG_ID, demo.COMPANY_ID, demo.FY_ID),
    )
    for pid, start, end in cur.fetchall():
        if end < TODAY.replace(day=1) - timedelta(days=61):
            lock(pid, "hard_locked")
        elif end < TODAY.replace(day=1):
            lock(pid, "soft_locked")
    for pid, start, end in fy["c2_current"]:
        if end < TODAY.replace(day=1):
            lock(pid, "hard_locked")


def coverage(cur) -> list[tuple[str, int]]:
    cur.execute(
        """
        SELECT c.table_schema || '.' || c.table_name
        FROM information_schema.columns c JOIN information_schema.tables t
          ON t.table_schema = c.table_schema AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'
        WHERE c.column_name = 'org_id' AND c.table_schema NOT IN ('pg_catalog', 'information_schema')
        ORDER BY 1
        """
    )
    tables = [t for (t,) in cur.fetchall()]
    # One round trip for every table instead of one each.
    union = " UNION ALL ".join(f"SELECT '{t}', count(*) FROM {t} WHERE org_id = '{ORG_ID}'::uuid" for t in tables)
    cur.execute(union)
    return [(t, n) for t, n in cur.fetchall()]


_STARTED = __import__("time").time()


def log(message: str) -> None:
    print(f"[{__import__('time').time() - _STARTED:6.0f}s] {message}", flush=True)


def main() -> int:
    from dotenv import dotenv_values

    env = dotenv_values(Path(__file__).resolve().parents[1] / "apps" / "api" / ".env")
    _point_demo_module_at_test_org()
    log("phase 1: master data and documents (pipelined, one transaction)")
    # Pipeline mode queues statements and waits only where a result is read: about 1,600 inserts
    # in a handful of round trips instead of one round trip each.
    with psycopg.connect(env["POSTGRES_DSN"]) as conn, conn.pipeline(), conn.cursor() as cur:
        demo.seed_org_and_company(cur)
        demo.seed_roles_and_users(cur, PASSWORD)
        demo.seed_coa(cur)
        periods = demo.seed_fiscal(cur, TODAY)
        demo.seed_tax(cur)
        demo.seed_parties(cur)
        demo.seed_banking(cur, TODAY)
        demo.seed_procurement(cur, TODAY)
        demo.seed_ap(cur, TODAY)
        demo.seed_ar(cur, TODAY)
        demo.seed_journals_and_gst(cur, TODAY, periods)
        demo.seed_billing_and_analytics(cur)
        demo.seed_workflow_definitions(cur)
        log("demo scenarios queued")
        seed_second_company_and_users(cur)
        seed_extra_accounts(cur)
        log("second company, auditor, accounts queued")
        fy = seed_fiscal_years(cur)
        vendor_keys, customer_keys = seed_parties(cur)
        log("40 vendors, 40 customers queued")
        ap = seed_ap_volume(cur, vendor_keys)
        log("AP bills queued")
        ar = seed_ar_volume(cur, customer_keys)
        log("AR invoices queued")
        bank = seed_bank_volume(cur)
        log("bank lines queued")
        seed_assets_accruals_recurring(cur)
        journal_ids = seed_month_journals(cur)
        log("journals queued; committing")
    log(f"phase 1 committed: {ap} AP bills, {ar} AR invoices, {bank} bank lines")
    log(f"phase 2: posting {len(journal_ids)} journals through the GL")
    posted, errors = post_journals(journal_ids)
    log(f"posted {posted}, failed {len(errors)}")
    log("phase 3: locking periods, then counting rows")
    for line in errors[:10]:
        print("  ", line)
    with psycopg.connect(env["POSTGRES_DSN"]) as conn, conn.cursor() as cur:
        cur.execute("SELECT set_config('app.current_org', %s, true)", (ORG_ID,))
        apply_locks(cur, fy)
    with psycopg.connect(env["POSTGRES_ADMIN_DSN"]) as conn, conn.cursor() as cur:  # every schema, read-only counts
        rows = coverage(cur)
    filled = [r for r in rows if r[1]]
    print(f"\nrows in {len(filled)} of {len(rows)} org tables:")
    for table, n in filled:
        print(f"  {table:55s} {n}")
    print(f"\nLogin: {demo.DEFAULT_EMAIL} / {PASSWORD}   org {ORG_ID}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
