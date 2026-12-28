#!/usr/bin/env bash
#
# Setup PostgreSQL and ClickHouse for swing_reversal_system.
# Transferable: run on any machine with Docker (or use existing Postgres/ClickHouse).
#
# Usage:
#   ./scripts/setup_databases.sh              # schema only (assumes .env or defaults)
#   ./scripts/setup_databases.sh --docker     # start Docker containers, then schema
#   ./scripts/setup_databases.sh --ingest     # schema + full CSV ingest
#   ./scripts/setup_databases.sh --docker --ingest
#
# Prerequisites:
#   - Docker & Docker Compose (if using --docker)
#   - Python with swing_reversal_system deps (pip install -r requirements.txt)
#   - For ingest: CSV files in data/historical/futures and data/historical/options
#

set -e

# Repo root = parent of swing_reversal_system (where this repo lives)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SWING_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$SWING_ROOT/.." && pwd)"

USE_DOCKER=false
RUN_INGEST=false
for arg in "$@"; do
  case "$arg" in
    --docker)  USE_DOCKER=true ;;
    --ingest)  RUN_INGEST=true ;;
  esac
done

# Load .env if present (so we can override defaults)
if [ -f "$SWING_ROOT/.env" ]; then
  set -a
  # shellcheck source=/dev/null
  source "$SWING_ROOT/.env"
  set +a
fi

# Defaults (match .env.example)
export DATABASE_URL="${DATABASE_URL:-postgresql://postgres:password@localhost:5432/swing_reversal}"
export CLICKHOUSE_HOST="${CLICKHOUSE_HOST:-localhost}"
export CLICKHOUSE_HTTP_PORT="${CLICKHOUSE_HTTP_PORT:-8123}"
export CLICKHOUSE_DATABASE_FUTURES="${CLICKHOUSE_DATABASE_FUTURES:-swing_futures}"
export CLICKHOUSE_DATABASE_OPTIONS="${CLICKHOUSE_DATABASE_OPTIONS:-swing_options}"
export CLICKHOUSE_USER="${CLICKHOUSE_USER:-default}"
export CLICKHOUSE_PASSWORD="${CLICKHOUSE_PASSWORD:-}"

echo "=== swing_reversal_system database setup ==="
echo "  SWING_ROOT=$SWING_ROOT"
echo "  REPO_ROOT=$REPO_ROOT"
echo "  DATABASE_URL=${DATABASE_URL%%@*}@***"
echo "  CLICKHOUSE futures DB: ${CLICKHOUSE_HOST}:${CLICKHOUSE_HTTP_PORT} db=${CLICKHOUSE_DATABASE_FUTURES}"
echo "  CLICKHOUSE options DB: ${CLICKHOUSE_HOST}:${CLICKHOUSE_HTTP_PORT} db=${CLICKHOUSE_DATABASE_OPTIONS}"

# --- Docker: start Postgres + ClickHouse ---
if [ "$USE_DOCKER" = true ]; then
  if ! command -v docker &>/dev/null; then
    echo "Error: Docker not found. Install Docker or run without --docker (use existing Postgres/ClickHouse)."
    exit 1
  fi
  echo ""
  echo "Starting Postgres and ClickHouse with Docker Compose..."
  cd "$SWING_ROOT"
  docker compose up -d
  echo "Waiting for services to be healthy..."
  sleep 2
  until docker compose exec -T postgres pg_isready -U postgres 2>/dev/null; do
    echo "  waiting for Postgres..."
    sleep 2
  done
  until curl -sf "http://${CLICKHOUSE_HOST}:${CLICKHOUSE_HTTP_PORT}/ping" 2>/dev/null; do
    echo "  waiting for ClickHouse..."
    sleep 2
  done
  echo "Containers are up."
fi

# --- Create ClickHouse databases for futures and options ---
echo ""
echo "Creating ClickHouse databases '${CLICKHOUSE_DATABASE_FUTURES}' and '${CLICKHOUSE_DATABASE_OPTIONS}' if not exists..."
CH_URL="http://${CLICKHOUSE_HOST}:${CLICKHOUSE_HTTP_PORT}/"
for DB_NAME in "$CLICKHOUSE_DATABASE_FUTURES" "$CLICKHOUSE_DATABASE_OPTIONS"; do
  if [ -z "$DB_NAME" ]; then
    continue
  fi
  # Use POST (HTTP GET is readonly in ClickHouse for modifying queries)
  if [ -n "$CLICKHOUSE_PASSWORD" ]; then
    curl -s "$CH_URL" --user "${CLICKHOUSE_USER}:${CLICKHOUSE_PASSWORD}" --data-binary "CREATE DATABASE IF NOT EXISTS ${DB_NAME}" || true
  else
    curl -s "$CH_URL" --data-binary "CREATE DATABASE IF NOT EXISTS ${DB_NAME}" || true
  fi
done
echo "Done."

# --- Python: init schema (and optionally ingest) ---
echo ""
echo "Initializing schemas via Python..."
cd "$REPO_ROOT"

init_postgres() {
  if python -m swing_reversal_system.data.ingest_csv_to_postgres --schema-only 2>/dev/null; then
    echo "  Postgres: schema created."
  else
    echo "  Postgres: schema init failed (is Postgres running and DATABASE_URL correct?)."
    return 1
  fi
}

init_clickhouse() {
  if python -m swing_reversal_system.data.ingest_csv_to_clickhouse --schema-only 2>/dev/null; then
    echo "  ClickHouse: schema created."
  else
    echo "  ClickHouse: schema init failed (is ClickHouse running and CLICKHOUSE_* set?)."
    return 1
  fi
}

init_postgres || true
init_clickhouse || true

if [ "$RUN_INGEST" = true ]; then
  echo ""
  echo "Running full CSV ingest..."
  python -m swing_reversal_system.data.ingest_csv_to_postgres || echo "  Postgres ingest failed."
  python -m swing_reversal_system.data.ingest_csv_to_clickhouse || echo "  ClickHouse ingest failed."
fi

echo ""
echo "=== Setup complete ==="
echo "  Postgres:  $DATABASE_URL"
echo "  ClickHouse futures DB:  http://${CLICKHOUSE_HOST}:${CLICKHOUSE_HTTP_PORT} database=${CLICKHOUSE_DATABASE_FUTURES}"
echo "  ClickHouse options DB:  http://${CLICKHOUSE_HOST}:${CLICKHOUSE_HTTP_PORT} database=${CLICKHOUSE_DATABASE_OPTIONS}"
echo ""
echo "To ingest CSVs later:"
echo "  export DATABASE_URL=\"$DATABASE_URL\""
echo "  export CLICKHOUSE_HOST=$CLICKHOUSE_HOST CLICKHOUSE_HTTP_PORT=$CLICKHOUSE_HTTP_PORT CLICKHOUSE_DATABASE_FUTURES=$CLICKHOUSE_DATABASE_FUTURES CLICKHOUSE_DATABASE_OPTIONS=$CLICKHOUSE_DATABASE_OPTIONS"
echo "  cd $REPO_ROOT"
echo "  python -m swing_reversal_system.data.ingest_csv_to_postgres"
echo "  python -m swing_reversal_system.data.ingest_csv_to_clickhouse"
