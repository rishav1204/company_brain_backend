"""Suggest a ledger from this organisation's own voucher history.

Suggestions are evidence from posted and draft lines. They never post, pay, or approve.
A sample smaller than three lines is capped below the UI prefill threshold.
"""

from __future__ import annotations

from app.services.db import get_db_conn, set_rls_org

_SAMPLE = 40
_PREFILL_FLOOR = 3


def rank_voucher_suggestions(rows: list[dict]) -> list[dict]:
    grouped: dict[str, dict] = {}
    order: list[str] = []
    for row in rows:
        account_id = str(row.get("account_id") or "")
        if not account_id:
            continue
        bucket = grouped.get(account_id)
        if bucket is None:
            bucket = {
                "account_id": account_id,
                "account_code": row.get("account_code"),
                "account_name": row.get("account_name"),
                "hits": 0,
                "evidence": [],
            }
            grouped[account_id] = bucket
            order.append(account_id)
        bucket["hits"] += 1
        if len(bucket["evidence"]) < 3:
            bucket["evidence"].append(
                {
                    "voucher_id": row.get("voucher_id"),
                    "voucher_number": row.get("voucher_number"),
                    "voucher_date": row.get("voucher_date"),
                    "narration": row.get("narration"),
                    "debit_amount": float(row.get("debit_amount") or 0),
                    "credit_amount": float(row.get("credit_amount") or 0),
                }
            )
    total = len(rows)
    if total == 0:
        return []
    ranked = sorted(order, key=lambda account_id: grouped[account_id]["hits"], reverse=True)
    suggestions: list[dict] = []
    for account_id in ranked[:3]:
        bucket = grouped[account_id]
        hits = int(bucket["hits"])
        ratio = hits / total
        confidence = round(ratio, 2) if total >= _PREFILL_FLOOR else min(round(ratio, 2), 0.6)
        suggestions.append(
            {
                "account_id": bucket["account_id"],
                "account_code": bucket["account_code"],
                "account_name": bucket["account_name"],
                "confidence": confidence,
                "reason": f"Used on {hits} of the last {total} matching voucher lines",
                "evidence": bucket["evidence"],
            }
        )
    return suggestions


class VoucherSuggestionService:
    def suggest(
        self,
        org_id: str,
        *,
        voucher_type: str | None = None,
        narration: str | None = None,
        party_type: str | None = None,
        party_id: str | None = None,
    ) -> list[dict]:
        party = (party_id or "").strip() or None
        note = (narration or "").strip() or None
        if not party and not note:
            return []
        rows = self._rows(
            org_id,
            voucher_type=(voucher_type or "").strip().lower() or None,
            narration=None if party else note,
            party_type=(party_type or "").strip().lower() or None,
            party_id=party,
        )
        if not rows and party and note:
            rows = self._rows(
                org_id,
                voucher_type=(voucher_type or "").strip().lower() or None,
                narration=note,
                party_type=None,
                party_id=None,
            )
        return rank_voucher_suggestions(rows)

    def _rows(
        self,
        org_id: str,
        *,
        voucher_type: str | None,
        narration: str | None,
        party_type: str | None,
        party_id: str | None,
    ) -> list[dict]:
        where = ["l.org_id = %s::uuid", "v.status <> 'cancelled'"]
        params: list = [org_id]
        if party_id:
            where.append("l.party_id = %s::uuid")
            params.append(party_id)
        if party_type:
            where.append("l.party_type = %s")
            params.append(party_type)
        if voucher_type:
            where.append("v.voucher_type = %s")
            params.append(voucher_type)
        if narration:
            escaped = narration.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{escaped}%"
            where.append("(l.narration ILIKE %s ESCAPE '\\' OR v.narration ILIKE %s ESCAPE '\\')")
            params.extend([like, like])
        params.append(_SAMPLE)
        with get_db_conn() as conn:
            set_rls_org(conn, org_id)
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT l.account_id::text, a.account_code, a.account_name,
                           v.id::text AS voucher_id, v.voucher_number, v.voucher_date::text,
                           l.narration, l.debit_amount::float8, l.credit_amount::float8
                    FROM erp.voucher_lines l
                    JOIN erp.vouchers v ON v.id = l.voucher_id AND v.org_id = l.org_id
                    JOIN erp.chart_of_accounts a ON a.id = l.account_id AND a.org_id = l.org_id
                    WHERE {' AND '.join(where)}
                    ORDER BY v.voucher_date DESC, v.created_at DESC, l.line_number
                    LIMIT %s
                    """,
                    params,
                )
                return [dict(row) for row in cur.fetchall()]


voucher_suggestion_service = VoucherSuggestionService()
