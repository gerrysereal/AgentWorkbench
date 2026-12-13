#!/usr/bin/env bash
# Publish extension ke Visual Studio Marketplace.
# Prasyarat: VSCE_PAT (Personal Access Token dengan scope Marketplace > Manage).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXT="$ROOT/vscode-extension"

if [ -z "${VSCE_PAT:-}" ]; then
  echo "VSCE_PAT belum diset. Buat token di https://dev.azure.com dan ekspor sebagai VSCE_PAT." >&2
  exit 1
fi

cd "$EXT"
if [ ! -d node_modules ]; then
  npm ci
fi
npm run typecheck
npm run compile

echo "Memeriksa metadata marketplace…"
npx --yes @vscode/vsce ls >/dev/null

echo "Publish ke marketplace (publisher: $(node -p "require('./package.json').publisher"))…"
npx --yes @vscode/vsce publish -p "$VSCE_PAT"

echo "Selesai. Verifikasi di https://marketplace.visualstudio.com/items?itemName=$(node -p "require('./package.json').publisher + '.' + require('./package.json').name")"
