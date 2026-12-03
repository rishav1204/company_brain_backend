"""Apply pending migrations using the owner DSN from backend/apps/api/.env.

Prefers POSTGRES_ADMIN_DSN. POSTGRES_DSN is the application role (flora_app)
and cannot own schema changes once row-level security is enforced.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = ROOT / "backend" / "apps" / "api" / ".env"
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from run_migrations import run  # noqa: E402


def load_dsn() -> str:
    if not ENV_PATH.is_file():
        raise SystemExit(f"Missing env file: {ENV_PATH}")
    found: dict[str, str] = {}
    for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if value and "USER:PASSWORD" not in value:
            found[key.strip()] = value
    dsn = found.get("POSTGRES_ADMIN_DSN") or found.get("POSTGRES_DSN") or ""
    if not dsn:
        raise SystemExit("POSTGRES_ADMIN_DSN or POSTGRES_DSN must be set in backend/apps/api/.env")
    return dsn


def main() -> int:
    dry_run = "--dry-run" in sys.argv
    dsn = load_dsn()
    migrations_dir = str(ROOT / "backend" / "migrations")
    if dry_run:
        print("Dry-run: listing pending migrations...")
        return run(dsn=dsn, migrations_dir=migrations_dir, dry_run=True)
    print("Applying pending migrations...")
    return run(dsn=dsn, migrations_dir=migrations_dir, dry_run=False)


if __name__ == "__main__":
    raise SystemExit(main())
