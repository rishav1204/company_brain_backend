from __future__ import annotations

import csv
import io
import re
from typing import Any


def parse_csv_statement(content: str, *, column_map: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Parse CSV bank statement into canonical rows."""
    col = column_map or {"date": "date", "amount": "amount", "type": "type", "reference": "reference", "narration": "narration"}
    reader = csv.DictReader(io.StringIO(content))
    rows: list[dict[str, Any]] = []
    for raw in reader:
        date_val = _pick(raw, col.get("date", "date"), "transaction_date", "txn date", "value date")
        amount_val = _pick(raw, col.get("amount", "amount"), "withdrawal", "deposit")
        type_val = _pick(raw, col.get("type", "type"), "dr/cr", "debit/credit")
        ref = _pick(raw, col.get("reference", "reference"), "ref", "cheque no")
        narr = _pick(raw, col.get("narration", "narration"), "description", "particulars", "remarks")
        amount = _parse_amount(amount_val, type_val, raw)
        if not date_val or amount == 0:
            continue
        tx_type = "credit" if amount > 0 else "debit"
        rows.append({
            "date": str(date_val)[:10],
            "amount": abs(amount),
            "type": tx_type,
            "reference": str(ref or "")[:128],
            "narration": str(narr or "")[:512],
        })
    return rows


def parse_mt940(content: str) -> list[dict[str, Any]]:
    """Minimal MT940 parser for :61: and :86: tags."""
    rows: list[dict[str, Any]] = []
    current_narration = ""
    for line in content.splitlines():
        line = line.strip()
        if line.startswith(":86:"):
            current_narration = line[4:].strip()
        elif line.startswith(":61:"):
            body = line[4:]
            m = re.match(r"(\d{6})(\d{4})?([CD])([\d,]+)", body.replace(",", "."))
            if not m:
                continue
            yy, mm, dd = int(body[0:2]), int(body[2:4]), int(body[4:6])
            year = 2000 + yy if yy < 80 else 1900 + yy
            dc = m.group(3)
            amount = float(m.group(4).replace(",", ""))
            rows.append({
                "date": f"{year:04d}-{mm:02d}-{dd:02d}",
                "amount": amount,
                "type": "credit" if dc == "C" else "debit",
                "reference": body[10:26].strip() if len(body) > 10 else "",
                "narration": current_narration,
            })
            current_narration = ""
    return rows


def parse_excel_statement(content: bytes) -> list[dict[str, Any]]:
    try:
        import openpyxl
    except ImportError:
        raise ValueError("openpyxl required for Excel statement import")
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    sheet = wb.active
    headers: list[str] = []
    raw_rows: list[dict] = []
    for i, row in enumerate(sheet.iter_rows(values_only=True)):
        if i == 0:
            headers = [str(c or "").strip().lower() for c in row]
            continue
        if not any(row):
            continue
        raw_rows.append({headers[j]: row[j] for j in range(min(len(headers), len(row))) if headers[j]})
    text = io.StringIO()
    if raw_rows:
        writer = csv.DictWriter(text, fieldnames=list(raw_rows[0].keys()))
        writer.writeheader()
        writer.writerows(raw_rows)
    return parse_csv_statement(text.getvalue())


def _pick(row: dict, *keys: str) -> str:
    lower = {str(k).lower(): v for k, v in row.items()}
    for k in keys:
        v = lower.get(k.lower())
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


def _parse_amount(amount_val: str, type_val: str, raw: dict) -> float:
    if amount_val:
        try:
            amt = float(str(amount_val).replace(",", ""))
        except ValueError:
            amt = 0.0
    else:
        dep = _pick(raw, "deposit", "credit")
        wit = _pick(raw, "withdrawal", "debit")
        try:
            amt = float(dep or 0) - float(wit or 0)
        except ValueError:
            amt = 0.0
    t = type_val.lower()
    if t in {"cr", "credit", "c"} and amt > 0:
        return abs(amt)
    if t in {"dr", "debit", "d"} and amt > 0:
        return -abs(amt)
    return amt


# --- PDF statements ---------------------------------------------------------------------------
# Text PDFs from Indian banks print one row per transaction: date, narration, (ref), amounts, balance.
# Column order differs by bank, so direction comes from the running balance, which also checks the
# amount. Wrapped narration lines are joined to the row above.

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_PDF_DATE = re.compile(
    r"^\s*(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})\b|^\s*(\d{1,2})[\s\-]([A-Za-z]{3})[a-z]*[\s\-,]+(\d{2,4})\b"
)
_PDF_MONEY = re.compile(r"(?<![\w.,/-])(-?\d{1,3}(?:,\d{2,3})*(?:,\d{3})?\.\d{2}|-?\d+\.\d{2})(?:\s?(Cr|Dr|CR|DR)\b)?")
_PDF_REF = re.compile(r"^(?=.*\d)[A-Z0-9]{8,}$|^\d{6}$")
_PDF_HEADER_WORDS = ("narration", "particulars", "withdrawal", "deposit", "balance", "value dt", "chq", "statement", "page ")


def _pdf_date(line: str) -> tuple[str, int] | None:
    m = _PDF_DATE.match(line)
    if not m:
        return None
    if m.group(1):
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        month = _MONTHS.get(m.group(5).lower()[:3])
        if not month:
            return None
        day, year = int(m.group(4)), int(m.group(6))
    if year < 100:
        year += 2000
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}", m.end()


def _pdf_money(match: re.Match) -> float:
    value = float(match.group(1).replace(",", ""))
    return -abs(value) if (match.group(2) or "").lower() == "dr" else value


def pdf_statement_text(content: bytes, *, password: str | None = None) -> list[str]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted and not reader.decrypt(password or ""):
            raise ValueError("This PDF is password protected: send the statement password" if not password else "Wrong PDF password")
        pages = [page.extract_text() or "" for page in reader.pages]
    except PdfReadError as exc:
        raise ValueError(f"Could not read PDF: {exc}") from exc
    if not any(p.strip() for p in pages):
        raise ValueError("This PDF has no text layer (a scan). Upload the bank's CSV/Excel export or a text PDF.")
    return pages


def parse_pdf_statement(content: bytes, *, password: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Return (rows, problems). Rows whose direction or amount the balance does not confirm go to problems."""
    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    prev_balance: float | None = None
    for page_no, text in enumerate(pdf_statement_text(content, password=password), 1):
        last_row: dict | None = None
        for raw in text.splitlines():
            line = " ".join(raw.split())
            if not line:
                continue
            lower = line.lower()
            money = list(_PDF_MONEY.finditer(line))
            if "opening balance" in lower or "balance b/f" in lower or "brought forward" in lower:
                if money:
                    prev_balance = _pdf_money(money[-1])
                last_row = None
                continue
            if "closing balance" in lower or lower.startswith("total"):
                last_row = None
                continue
            dated = _pdf_date(line)
            if not dated:
                header_hits = sum(w in lower for w in _PDF_HEADER_WORDS)
                if last_row is not None and not money and header_hits < 2 and not lower.startswith("page"):
                    last_row["narration"] = f"{last_row['narration']} {line}"[:512]
                else:
                    last_row = None
                continue
            date, body_start = dated
            if len(money) < 2:  # a dated line without amount and balance is not a transaction row
                last_row = None
                continue
            balance = _pdf_money(money[-1])
            amounts = [abs(_pdf_money(m)) for m in money[:-1]]
            body = line[body_start:money[0].start()].strip()
            second = _pdf_date(body)  # value date printed after the transaction date
            if second:
                body = body[second[1]:].strip()
            words = body.split()
            if words and _pdf_date(words[-1]):  # value date printed just before the amounts
                words.pop()
            reference = ""
            if words and _PDF_REF.match(words[-1]):
                reference = words.pop()
            narration = " ".join(words)

            amount, tx_type = None, None
            if prev_balance is not None:
                delta = round(balance - prev_balance, 2)
                amount = next((a for a in amounts if a > 0 and abs(a - abs(delta)) < 0.01), None)
                if amount is not None:
                    tx_type = "credit" if delta > 0 else "debit"
            elif len(amounts) == 2 and (amounts[0] == 0) != (amounts[1] == 0):
                # no balance to compare yet: withdrawal column comes before deposit in Indian layouts
                amount, tx_type = (amounts[0], "debit") if amounts[0] else (amounts[1], "credit")
            elif amounts and money[0].group(2):
                amount = amounts[0]
                tx_type = "debit" if money[0].group(2).lower() == "dr" else "credit"
            prev_balance = balance
            if amount is None or tx_type is None:
                problems.append(f"page {page_no}: {date} {narration[:60]!r}: amount/direction not confirmed by the balance")
                last_row = None
                continue
            last_row = {
                "date": date,
                "amount": amount,
                "type": tx_type,
                "reference": (reference or f"pdf-{len(rows) + 1}")[:128],
                "narration": narration,
            }
            rows.append(last_row)
    if not rows and not problems:
        raise ValueError("No transactions found in this PDF")
    return rows, problems
