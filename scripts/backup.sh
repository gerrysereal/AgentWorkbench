#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [ -f .env ]; then
  set -a
  . ./.env
  set +a
fi
OUT="${1:-backups}"
mkdir -p "$OUT"
STAMP="$(date +%Y%m%d-%H%M%S)"
DB_FILE="$OUT/agent_platform-$STAMP.sql.gz"
docker exec agent-postgres pg_dump -U "${POSTGRES_USER:-agent_admin}" -d "${POSTGRES_DB:-agent_platform}" | gzip > "$DB_FILE"
echo "database backup -> $DB_FILE"
if [ "${INCLUDE_WORKSPACE:-0}" = "1" ]; then
  WS_FILE="$OUT/workspace-$STAMP.tar.gz"
  tar -czf "$WS_FILE" workspace 2>/dev/null || true
  echo "workspace backup -> $WS_FILE"
fi