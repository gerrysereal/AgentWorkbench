#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "[1/4] syntax check python"
python3 -m py_compile gateway/*.py mcp_servers/*.py

echo "[2/4] extension typecheck + build + VSIX"
(cd vscode-extension && npm ci && npm run typecheck && npm run compile && npx vsce package --no-dependencies)

echo "[3/4] docker images build"
docker compose build

echo "[4/4] done"
echo "VSIX: $(ls -1 vscode-extension/*.vsix 2>/dev/null | tail -1)"