"""Eval for the bank-line AI classifier (Week 5). Runs the real pipeline (gateway, confidence cut,
account checks) on eval/bank_line_ai_cases.json against one or more models.

Usage (from backend/apps/api, costs API credits):
  PYTHONPATH=. .venv/Scripts/python.exe ../../eval/run_bank_line_ai.py [model ...]
Defaults to claude-haiku-5-5 and claude-opus-5-6 (the route uses the standard model).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORG = "44444444-4444-4444-8444-444444444444"  # test tenant: billing and AI governance rows land there


def grade(cases: list[dict], picks: dict[str, str | None]) -> dict:
    rows, correct, wrong, missed = [], 0, 0, 0
    for case in cases:
        got = picks.get(case["id"])
        ok_set = {case["expect"], *case.get("also_ok", [])}
        if got in ok_set:
            verdict = "ok"
            correct += 1
        elif got is None:
            verdict = "missed"
            missed += 1
        else:
            verdict = "WRONG"
            wrong += 1
        rows.append({"id": case["id"], "expect": case["expect"], "got": got, "verdict": verdict})
    n = len(cases)
    return {"n": n, "correct": correct, "wrong": wrong, "missed": missed,
            "accuracy": round(correct / n, 3), "wrong_rate": round(wrong / n, 3), "rows": rows}


def run(model: str, data: dict) -> dict:
    from app.modules.finance_os.domain_intelligence.reconciliation.bank_line_ai import suggest_accounts
    from app.services.ai_gateway.types import ExecutionClass
    from app.services.llm_provider import llm_provider

    def generate(system: str, user: str) -> dict:
        return llm_provider.generate_json(
            ORG, system, user, estimated_tokens=2500, operation_code="reconciliation.bank_line_ai.eval",
            execution_class=ExecutionClass.ANSWER, max_output_tokens=2500, model_override=model,
        )

    lines = [{"id": c["id"], "description": c["narration"], "amount": c["amount"], "transaction_type": c["type"]}
             for c in data["cases"]]
    t = time.time()
    out = suggest_accounts(ORG, lines, data["accounts"], data["past_postings"], generate=generate)
    seconds = round(time.time() - t, 1)
    picks = {p["line_id"]: p["account_code"] for p in out}
    return {"model": model, "seconds": seconds, **grade(data["cases"], picks)}


def main() -> int:
    import app.main  # noqa: F401  (config, gateway and ports as the app wires them)

    data = json.loads((HERE / "bank_line_ai_cases.json").read_text(encoding="utf-8"))
    models = sys.argv[1:] or ["claude-haiku-5-5", "claude-opus-5-6"]
    results = [run(m, data) for m in models]
    for r in results:
        print(f"{r['model']}: {r['correct']}/{r['n']} ok, {r['wrong']} WRONG account, {r['missed']} missed, {r['seconds']}s")
        for row in r["rows"]:
            if row["verdict"] != "ok":
                print(f"    {row['verdict']:6} {row['id']}: expected {row['expect']}, got {row['got']}")
    (HERE / "bank_line_ai_last_run.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    # bar: a confidently wrong account is the costly error
    return 0 if all(r["wrong_rate"] <= 0.07 and r["accuracy"] >= 0.7 for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
