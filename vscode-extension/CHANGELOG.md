# Changelog

## 0.2.0 — Local Coding Execution

- Workspace context otomatis (folder, file aktif, open files, selection, diagnostik) disuntikkan ke chat.
- File reader & code search (regex/teks, dibatasi & mengabaikan node_modules/dist).
- Diagnostics viewer (error/warning workspace/aktif).
- File editing: sisipkan/ganti selection dari balasan agent.
- Diff review: preview `vscode.diff` sebelum menerapkan perubahan (approval).
- Terminal executor: allowlist binary, tanpa shell, timeout, environment tersanitasi, approval.
- Test runner: deteksi otomatis (npm/go/cargo/pytest) + jalankan dengan approval.
- Approval manager terpusat (kebijakan per operasi: ask/allow/deny).
- Commands baru: workspaceContext, readFile, searchCode, diagnostics, applyResponse, runCommand, runTests.
- Settings baru: includeWorkspaceContext, contextMaxChars, commandTimeoutSec, allowedCommands, approvals.*.

## 0.1.0 — MVP

- Sidebar chat (WebviewView) dengan streaming SSE ke gateway AgentWorkbench.
- Login API key via SecretStorage + verifikasi `/v1/models`.
- Model selector dari `/v1/models`.
- Usage display dari `/v1/usage` (auto-refresh).
- Command: login, logout, select model, refresh usage, set base URL, new chat.
- Fondasi packaging VSIX/Marketplace (`vsce`).