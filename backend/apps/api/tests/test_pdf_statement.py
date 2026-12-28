from __future__ import annotations

import io

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.modules.erp.banking.engine.statement_engine import parse_pdf_statement


def _pdf(lines: list[str], *, password: str | None = None) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = 800
    for line in lines:
        if line == "<page>":
            c.showPage()
            y = 800
            continue
        c.drawString(30, y, line)
        y -= 14
    c.save()
    data = buf.getvalue()
    if password:
        from pypdf import PdfReader, PdfWriter

        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
        writer.encrypt(password, algorithm="AES-256")
        out = io.BytesIO()
        writer.write(out)
        data = out.getvalue()
    return data


HDFC = [
    "HDFC BANK LTD   Statement of account",
    "Date  Narration  Chq./Ref.No.  Value Dt  Withdrawal Amt.  Deposit Amt.  Closing Balance",
    "Opening Balance 1,00,000.00",
    "01/12/26  NEFT CR-ACME TRADERS INV 117  N335261234567890  01/12/26  25,000.00  1,25,000.00",
    "02/12/26  POS 4512XXXX AMAZON  000000123456  02/12/26  1,499.50  1,23,500.50",
    "03/12/26  SALARY BATCH DEC26 PAYROLL  SAL20261203  03/12/26  50,000.00  73,500.50",
    "          TO 14 EMPLOYEES",
    "<page>",
    "Page 2 of 2",
    "04/12/26  BANK CHARGES GST  04/12/26  118.00  73,382.50",
    "05/12/26  INT CREDIT DEC26  05/12/26  382.50  73,765.00",
    "Closing Balance 73,765.00",
]


def test_hdfc_style_rows_follow_the_running_balance() -> None:
    rows, problems = parse_pdf_statement(_pdf(HDFC))
    assert problems == []
    assert [(r["date"], r["type"], r["amount"]) for r in rows] == [
        ("2026-12-01", "credit", 25000.0),
        ("2026-12-02", "debit", 1499.5),
        ("2026-12-03", "debit", 50000.0),
        ("2026-12-04", "debit", 118.0),
        ("2026-12-05", "credit", 382.5),
    ]
    assert rows[0]["reference"] == "N335261234567890"
    assert rows[2]["narration"] == "SALARY BATCH DEC26 PAYROLL TO 14 EMPLOYEES"  # wrapped line joined
    assert "Page" not in rows[3]["narration"]


def test_sbi_style_without_opening_balance() -> None:
    sbi = [
        "Txn Date  Description  Debit  Credit  Balance",
        "01 Dec 2026  BY TRANSFER-UPI/CR/RELIANCE  10,000.00  60,000.00 Cr",
        "02 Dec 2026  TO TRANSFER-NEFT MSEDCL POWER  2,500.00  57,500.00 Cr",
        "03 Dec 2026  ATM WDL  500.00  57,000.00 Cr",
    ]
    rows, problems = parse_pdf_statement(_pdf(sbi))
    # nothing to compare the first row's balance with, and one column is blank: left for a person
    assert len(problems) == 1 and "2026-12-01" in problems[0]
    assert [(r["type"], r["amount"]) for r in rows] == [("debit", 2500.0), ("debit", 500.0)]


def test_amount_the_balance_does_not_confirm_is_not_imported() -> None:
    bad = ["Opening Balance 1,000.00", "01/12/26 SOMETHING 200.00 1,500.00", "02/12/26 FEE 100.00 1,400.00"]
    rows, problems = parse_pdf_statement(_pdf(bad))
    assert len(problems) == 1
    assert [(r["type"], r["amount"]) for r in rows] == [("debit", 100.0)]  # chain continues from the printed balance


def test_password_protected_statement() -> None:
    data = _pdf(HDFC, password="ABCDE1234F")
    with pytest.raises(ValueError, match="password protected"):
        parse_pdf_statement(data)
    with pytest.raises(ValueError, match="Wrong PDF password"):
        parse_pdf_statement(data, password="nope")
    rows, _ = parse_pdf_statement(data, password="ABCDE1234F")
    assert len(rows) == 5


def test_scan_without_text_is_refused_clearly() -> None:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.rect(10, 10, 100, 100)
    c.save()
    with pytest.raises(ValueError, match="no text layer"):
        parse_pdf_statement(buf.getvalue())


def test_not_a_pdf() -> None:
    with pytest.raises(ValueError):
        parse_pdf_statement(b"date,amount\n")
