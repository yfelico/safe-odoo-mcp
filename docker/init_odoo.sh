#!/usr/bin/env bash
# Creates the Odoo "demo" database (with demo data) and a test user with an API
# key, which is written to .env. Safe to re-run: an existing database is reused
# and the API key is rotated.
#
# Usage: ./docker/init_odoo.sh [odoo19|odoo20]   (default: odoo19)
set -euo pipefail

cd "$(dirname "$0")/.."

readonly PROFILE="${1:-odoo19}"
readonly DB_NAME="demo"
readonly MODULES="sale_management,stock,account"
readonly ENV_FILE=".env"
readonly TEST_LOGIN="mcp_test"
readonly COMPOSE=(docker compose -f docker/docker-compose.yml --profile "$PROFILE")

fail() {
  echo "init_odoo: $1" >&2
  exit 1
}

# Replaces KEY=... in .env, or appends it.
set_env_value() {
  local key="$1" value="$2"
  if grep -q "^${key}=" "$ENV_FILE"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "$ENV_FILE"
  else
    printf '%s=%s\n' "$key" "$value" >>"$ENV_FILE"
  fi
}

case "$PROFILE" in
  odoo19 | odoo20) ;;
  *) fail "unknown profile '$PROFILE' (use odoo19 or odoo20)" ;;
esac

if [[ ! -f "$ENV_FILE" ]]; then
  cp .env.example "$ENV_FILE"
  fail "created $ENV_FILE from .env.example; set POSTGRES_PASSWORD and run again"
fi

set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a
[[ -n "${POSTGRES_PASSWORD:-}" ]] || fail "POSTGRES_PASSWORD is empty in $ENV_FILE"

"${COMPOSE[@]}" up -d --wait db

database_exists() {
  "${COMPOSE[@]}" exec -T db psql -U odoo -d postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname = '${DB_NAME}'" | grep -q 1
}

if database_exists; then
  echo "init_odoo: database '${DB_NAME}' already exists, skipping creation"
else
  echo "init_odoo: creating '${DB_NAME}' with ${MODULES} and demo data (takes a few minutes)"
  # Odoo 19 loads demo data only with --with-demo.
  "${COMPOSE[@]}" run --rm -T "$PROFILE" odoo -d "$DB_NAME" -i "$MODULES" --with-demo \
    --stop-after-init --no-http
fi

echo "init_odoo: creating test user '${TEST_LOGIN}' and API key"
key_line="$(
  "${COMPOSE[@]}" run --rm -T -e ODOO_TECH_LOGIN="$TEST_LOGIN" "$PROFILE" \
    odoo shell -d "$DB_NAME" --no-http --log-level=warn <docker/odoo_create_test_user.py |
    grep '^ODOO_API_KEY=' | tail -n 1
)"
[[ -n "$key_line" ]] || fail "could not generate the API key"

set_env_value ODOO_URL "http://localhost:${ODOO_PORT:-8069}"
set_env_value ODOO_DB "$DB_NAME"
set_env_value ODOO_API_KEY "${key_line#ODOO_API_KEY=}"
echo "init_odoo: ODOO_URL, ODOO_DB and ODOO_API_KEY updated in $ENV_FILE"

"${COMPOSE[@]}" up -d "$PROFILE"
echo "init_odoo: done. Odoo: http://localhost:${ODOO_PORT:-8069}"
