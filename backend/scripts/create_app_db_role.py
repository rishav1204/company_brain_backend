"""Create a non-owner database role that cannot bypass row-level security.

The Neon owner role bypasses RLS, so tenant policies do nothing for app traffic.
This script creates ``flora_app`` (NOBYPASSRLS, not a table owner) and grants
DML on application schemas. Migrations stay on the owner DSN.

Usage (from repo root, owner DSN in the environment):

    python backend/scripts/create_app_db_role.py

Writes POSTGRES_ADMIN_DSN and switches POSTGRES_DSN in backend/apps/api/.env.
Does not print the new password.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from urllib.parse import quote, urlparse, urlunparse

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

ENV_PATH = Path(__file__).resolve().parents[1] / "apps" / "api" / ".env"
ROLE = "flora_app"


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        raise SystemExit(f"Missing {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        values[key.strip()] = raw.strip()
    return values


def _upsert(path: Path, updates: dict[str, str]) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        if not line or line.lstrip().startswith("#") or "=" not in line:
            out.append(line)
            continue
        key, _, _raw = line.partition("=")
        key = key.strip()
        if key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            out.append(line)
    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={value}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _replace_user(dsn: str, user: str, password: str) -> str:
    parsed = urlparse(dsn)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    netloc = f"{quote(user, safe='')}:{quote(password, safe='')}@{host}{port}"
    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment))


def main() -> None:
    env = _read_env(ENV_PATH)
    admin_dsn = env.get("POSTGRES_ADMIN_DSN") or env.get("POSTGRES_DSN") or ""
    if not admin_dsn:
        raise SystemExit("POSTGRES_DSN is empty")
    password = secrets.token_hex(24)
    with psycopg.connect(admin_dsn, row_factory=dict_row, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,))
            exists = cur.fetchone() is not None
            role_stmt = sql.SQL(
                "ALTER ROLE {} WITH LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
                if exists
                else "CREATE ROLE {} WITH LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
            ).format(sql.Identifier(ROLE), sql.Literal(password))
            cur.execute(role_stmt)
            cur.execute("SELECT current_database() AS name")
            database = cur.fetchone()["name"]
            cur.execute(f'GRANT CONNECT ON DATABASE "{database}" TO "{ROLE}"')
            cur.execute(
                """
                SELECT nspname FROM pg_namespace
                WHERE nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema'
                ORDER BY 1
                """
            )
            schemas = [row["nspname"] for row in cur.fetchall()]
            owner = conn.info.user
            for schema in schemas:
                cur.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO "{ROLE}"')
                cur.execute(
                    f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO "{ROLE}"'
                )
                cur.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{schema}" TO "{ROLE}"')
                cur.execute(f'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA "{schema}" TO "{ROLE}"')
                cur.execute(
                    f'ALTER DEFAULT PRIVILEGES FOR ROLE "{owner}" IN SCHEMA "{schema}" '
                    f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "{ROLE}"'
                )
                cur.execute(
                    f'ALTER DEFAULT PRIVILEGES FOR ROLE "{owner}" IN SCHEMA "{schema}" '
                    f'GRANT USAGE, SELECT ON SEQUENCES TO "{ROLE}"'
                )
            cur.execute(
                """
                SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s
                """,
                (ROLE,),
            )
            role = cur.fetchone()
    if role["rolsuper"] or role["rolbypassrls"]:
        raise SystemExit(f"{ROLE} still bypasses RLS")
    app_dsn = _replace_user(admin_dsn, ROLE, password)
    _upsert(
        ENV_PATH,
        {
            "POSTGRES_ADMIN_DSN": admin_dsn,
            "POSTGRES_DSN": app_dsn,
            "REQUIRE_APP_RLS_ROLE": "1",
        },
    )
    print(f"created_or_updated {ROLE} on {len(schemas)} schemas; POSTGRES_DSN now uses {ROLE}")


if __name__ == "__main__":
    main()
