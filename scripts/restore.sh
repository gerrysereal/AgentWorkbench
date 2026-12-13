#!/usr/bin/env bash
set -euo pipefail
if [ $# -lt 1 ]; then
  echo "usage: $0 <backup.sql.gz>" >&2
  exit 2
fi
FILE="$1"
if [ ! -f "$FILE" ]; then
  echo "file tidak ditemukan: $FILE" >&2
  exit 2
fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [ -f .env ]; then
  set -a
  . ./.env
  set +a
fi
gunzip -c "$FILE" | docker exec -i agent-postgres psql -U "${POSTGRES_USER:-agent_admin}" -d "${POSTGRES_DB:-agent_platform}"
echo "restore selesai dari $FILE"