"""Generate typed JSON schemas for the copilot tool catalog from the ERP function signatures.

Finance OS code may not import ERP modules at runtime (Wave 1 ACL), so the schemas are
generated here and checked in. A test fails when the file and the catalog drift.

Usage (from repo root):
    backend/apps/api/.venv/Scripts/python.exe backend/scripts/gen_tool_schemas.py
"""

from __future__ import annotations

import importlib
import inspect
import json
import sys
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1] / "apps" / "api"
sys.path.insert(0, str(API_ROOT))

OUT = API_ROOT / "app" / "modules" / "finance_os" / "platform_ai_runtime" / "tools" / "tool_schemas.json"

# Filled by the runtime, never by the model.
INJECTED = {
    "self", "org_id", "organization_id", "conn", "actor_id", "created_by", "approved_by", "posted_by",
    "submitted_by", "user_id", "human_approved", "roles", "permissions", "attrs", "branch_ids", "idempotency_key",
}


def json_type(annotation: object) -> dict:
    text = str(annotation if isinstance(annotation, str) else getattr(annotation, "__name__", annotation))
    text = text.replace("typing.", "").replace("Optional[", "").replace(" | None", "").replace("None | ", "").strip("[] ")
    lowered = text.lower()
    if lowered.startswith(("list", "tuple", "sequence", "iterable", "set")):
        inner = "object" if "dict" in lowered else "string"
        return {"type": "array", "items": {"type": inner}}
    if lowered.startswith(("dict", "mapping")):
        return {"type": "object"}
    if lowered == "bool":
        return {"type": "boolean"}
    if lowered == "int":
        return {"type": "integer"}
    if lowered in {"float", "decimal"}:
        return {"type": "number"}
    if lowered in {"str", "date", "datetime", "uuid"}:
        return {"type": "string"}
    return {}


def schema_for(spec) -> dict:
    from app.modules.finance_os.platform_ai_runtime.loop.tiers import tier_for
    from app.modules.finance_os.platform_ai_runtime.tools.tool_spec import normalize_tool_security

    fn = getattr(getattr(importlib.import_module(spec.module), spec.service), spec.fn)
    properties: dict[str, dict] = {}
    required = list(spec.required)
    for param in inspect.signature(fn).parameters.values():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        if param.name in INJECTED or param.name == spec.actor_kwarg or param.name in spec.defaults:
            continue
        properties[param.name] = json_type(param.annotation)
        if param.default is param.empty and param.name not in required:
            required.append(param.name)  # the function cannot run without it
    for name in required:
        properties.setdefault(name, {"type": "string"})
    tier = tier_for(normalize_tool_security(spec))
    kind = {
        "T0": "Read only.",
        "T1": "Draft: returns a preview card the user confirms. Nothing is saved until they do.",
        "T2": "Commit: never runs here. It is queued for human approval.",
    }[tier]
    doc = (inspect.getdoc(fn) or "").split("\n")[0].strip()
    summary = doc or spec.method.replace("_", " ").capitalize() + "."
    return {
        "description": f"{summary} {kind}",
        "input_schema": {"type": "object", "properties": properties, "required": required},
    }


def main() -> int:
    from app.modules.finance_os.platform_ai_runtime.tools.catalog import ALL_SPECS

    schemas: dict[str, dict] = {}
    failed: list[str] = []
    for spec in ALL_SPECS:
        try:
            schemas[f"{spec.tool}.{spec.method}"] = schema_for(spec)
        except Exception as exc:  # keep going; the runtime falls back to required-only schemas
            failed.append(f"{spec.tool}.{spec.method}: {exc}")
    OUT.write_text(json.dumps(schemas, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {len(schemas)} schemas to {OUT.name}; {len(failed)} failed")
    for line in failed:
        print("  ", line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
