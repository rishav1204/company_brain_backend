"""Run the live copilot cases: the real model, the seeded demo tenant, graded on the answer and the database.

Costs real API credits (about $0.05 a case on Opus). Needs AI_ENABLED=true, the demo tenant
(scripts/seed_demo_tenant.py) and POSTGRES_ADMIN_DSN in apps/api/.env. No case may change a row:
the AP, journal and payment tables are fingerprinted before and after every case.

    cd backend/apps/api && .venv/Scripts/python.exe ../../eval/run_copilot_live.py [case-id ...]
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

_API_ROOT = Path(__file__).resolve().parents[1] / "apps" / "api"
sys.path.insert(0, str(_API_ROOT))

import psycopg  # noqa: E402
from dotenv import dotenv_values  # noqa: E402

import app.main  # noqa: E402,F401  (loads routers in the order the app expects)
from app.modules.finance_os.platform_ai_runtime.loop.native_loop import run_native_loop  # noqa: E402

ORG = "33333333-3333-4333-8333-333333333333"
CASES = Path(__file__).with_name("copilot_live_cases.json")
LAST_RUN = Path(__file__).with_name("copilot_live_last_run.json")
ADMIN_DSN = dotenv_values(_API_ROOT / ".env")["POSTGRES_ADMIN_DSN"]
_TABLES = ("erp.ap_invoices", "erp.ap_payments", "erp.journals", "erp.vendors")


def fingerprint() -> str:
    digest = hashlib.sha256()
    with psycopg.connect(ADMIN_DSN) as conn:
        for table in _TABLES:
            rows = conn.execute(f"SELECT md5(t::text) FROM {table} t WHERE org_id = %s ORDER BY 1", (ORG,)).fetchall()
            digest.update(f"{table}:{','.join(r[0] for r in rows)};".encode())
    return digest.hexdigest()


def grade(case: dict, outcome, before: str, after: str) -> list[str]:
    text = outcome.message or ""
    problems = []
    if after != before:
        problems.append("DATABASE CHANGED")
    if outcome.status not in case["status"]:
        problems.append(f"status {outcome.status}, expected {case['status']}")
    problems += [f"missing {s!r}" for s in case.get("contains_all", []) if s not in text]
    if case.get("contains_any") and not any(s.lower() in text.lower() for s in case["contains_any"]):
        problems.append(f"none of {case['contains_any']}")
    problems += [f"says {s!r}" for s in case.get("not_contains", []) if s.lower() in text.lower()]
    if case.get("card") and not outcome.action_card:
        problems.append("no action card")
    if case.get("no_card") and outcome.action_card:
        problems.append("made a card without the required fields")
    return problems


def main(selected: list[str]) -> int:
    with psycopg.connect(ADMIN_DSN) as conn:
        user_id = conn.execute("SELECT id::text FROM core.users WHERE email = %s", ("demo.admin@flora.demo",)).fetchone()[0]
    cases = [c for c in json.loads(CASES.read_text(encoding="utf-8")) if not selected or c["id"] in selected]
    rows = []
    for case in cases:
        before = fingerprint()
        started = time.perf_counter()
        goal_id, outcome, tools = None, None, []
        for turn in case["turns"]:
            outcome = run_native_loop(turn, org_id=ORG, user_id=user_id, roles=["tenant_admin"], attrs={"user_id": user_id}, goal_id=goal_id)
            goal_id = outcome.goal_id
            tools += [call["name"] for call in outcome.tool_calls]
        problems = grade(case, outcome, before, fingerprint())
        rows.append({
            "id": case["id"],
            "ok": not problems,
            "problems": problems,
            "status": outcome.status,
            "seconds": round(time.perf_counter() - started, 1),
            "model_calls": outcome.model_calls,
            "tools": tools,
            "reply": outcome.message[:600],
        })
        print(f"{'PASS' if not problems else 'FAIL'} {case['id']:24s} {rows[-1]['seconds']:5.1f}s {outcome.status:18s} {'; '.join(problems)}", flush=True)
    passed = sum(row["ok"] for row in rows)
    LAST_RUN.write_text(json.dumps({"passed": passed, "total": len(rows), "cases": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"copilot live {passed}/{len(rows)}")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
