"""Fixed multi-step jobs the model can choose by name. They do not post or pay."""

from __future__ import annotations

PLAYBOOKS: dict[str, list[str]] = {
    "month_end_close": [
        "List unposted journals",
        "List open AP and AR items",
        "Prepare the close pack",
        "Stop before submit. A person submits the close.",
    ],
    "gst_prep": [
        "Summarise GST liability from posted invoices",
        "List returns that are not filed",
        "Stop before filing. Filing stays on the approval gate.",
    ],
    "collections": [
        "List overdue customer invoices",
        "Draft a collection note",
        "Do not record a receipt unless the user confirms a card.",
    ],
}


def run_playbook(name: str) -> dict:
    steps = PLAYBOOKS.get(name)
    if not steps:
        return {"status": "error", "detail": f"unknown_playbook:{name}"}
    return {"status": "ok", "name": name, "steps": steps, "writes": False}
