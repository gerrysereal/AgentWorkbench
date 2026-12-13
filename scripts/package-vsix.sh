#!/usr/bin/env bash
# Build VSIX deterministik + checksum untuk distribusi privat maupun marketplace.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXT="$ROOT/vscode-extension"
OUT="$ROOT/artifacts"
mkdir -p "$OUT"

cd "$EXT"
if [ ! -d node_modules ]; then
  npm ci
fi
npm run typecheck
npm run compile

VERSION="$(node -p "require('./package.json').version")"
TARGET="$OUT/agentworkbench-vscode-${VERSION}.vsix"
npx --yes @vscode/vsce package --no-dependencies -o "$TARGET"
sha256sum "$TARGET" > "$TARGET.sha256"

echo "VSIX: $TARGET"
cat "$TARGET.sha256"
