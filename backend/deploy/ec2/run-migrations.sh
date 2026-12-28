#!/usr/bin/env bash
# Run database migrations against Neon (one-off before first prod deploy).
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/company-brain}"
ENV_FILE="${APP_DIR}/.env"
MIGRATIONS_DIR="${APP_DIR}/backend/migrations"

# Don't `source` .env: unquoted values such as "...?sslmode=require&channel_binding=require" break in bash.
# The container reads .env itself (compose env_file), so only check the key is there.
if ! grep -qE '^POSTGRES_(ADMIN_)?DSN=.' "${ENV_FILE}" 2>/dev/null; then
  echo "ERROR: POSTGRES_DSN missing from ${ENV_FILE}. Run bootstrap.sh first."
  exit 1
fi

echo "==> Running migrations from ${MIGRATIONS_DIR}"
cd "${APP_DIR}"
# The host has no Python; run inside the API image, which has it and psycopg.
# Migrations need the owner (POSTGRES_ADMIN_DSN); the app user cannot create tables.
docker compose -f backend/deploy/ec2/docker-compose.prod.yml run --rm --no-deps \
  -v "${APP_DIR}/backend:/backend" -w /backend \
  api sh -c 'python scripts/run_migrations.py --dsn "${POSTGRES_ADMIN_DSN:-$POSTGRES_DSN}" --migrations-dir migrations'

echo "==> Migrations complete"
