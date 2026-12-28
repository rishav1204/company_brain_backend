from __future__ import annotations

from app.modules.erp.query_services import reconciliation_queries


def load_reconciliation(org_id: str) -> dict:
    # Read only: this used to run the whole reconciliation scan (matching, AI drafts, auto-post rules) a second
    # time every morning, about 250 s of the analytics job.
    status = reconciliation_queries.status(org_id)
    total = int(status["total_lines"])
    return {
        "unreconciled_count": int(status["unreconciled_count"]),
        "open_exceptions": int(status["open_exceptions"]),
        "reconciliation_rate": round(status["matched_lines"] / total * 100.0, 2) if total else 100.0,
    }
