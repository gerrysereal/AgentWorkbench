# AgentWorkbench — VS Code Extension

Integrasi native VS Code untuk **AgentWorkbench**: sidebar chat, streaming SSE, pemilihan model, autentikasi API key aman, dan tampilan usage.

## Fitur (MVP)

- **Sidebar chat** (Activity Bar → AgentWorkbench) dengan riwayat percakapan dalam sesi.
- **Streaming** balasan token-by-token via gateway `POST /v1/chat/completions` (`stream: true`).
- **Model selector** dari `GET /v1/models` (tersinkron dengan command `AgentWorkbench: Select Model`).
- **Autentikasi** API key disimpan di VS Code **SecretStorage** (tidak di settings/plaintext).
- **Usage display** dari `GET /v1/usage` (token, request, cache, biaya, sisa budget), auto-refresh tiap 60s.
- **Stop generation** (AbortController) dan **New Chat**.

## Local Coding Execution (0.2.0)

- **Workspace context**: blok `<workspace_context>` (folder, file aktif, open files, selection, diagnostik) otomatis dikirim ke chat (dapat dimatikan).
- **File reader & code search**: buka file workspace / cari regex-teks dengan cepat.
- **Diagnostics**: ringkasan error/warning aktif.
- **File editing + diff review**: command `Apply Response (Diff Review)` menampilkan `vscode.diff` lalu menerapkan setelah approval.
- **Terminal executor**: allowlist binary, **tanpa shell**, timeout, environment tersanitasi, approval modal.
- **Test runner**: deteksi otomatis (`npm test`, `go test ./...`, `cargo test`, `pytest`) lalu jalankan.
- **Approval manager**: kebijakan per operasi `ask|allow|deny` untuk terminal/tests/fileEdit.

## Prasyarat

1. Gateway AgentWorkbench berjalan dan reachable (mis. `http://127.0.0.1:8000`).
2. API key: `GATEWAY_API_KEY` admin, atau key hasil `POST /v1/keys`.

## Mulai

1. Buka Activity Bar → ikon **AgentWorkbench**.
2. Klik **Login** → isi Gateway URL dan API key. Ekstensi memverifikasi dengan `GET /v1/models`.
3. Pilih model di dropdown, ketik pesan, Enter untuk kirim (Shift+Enter baris baru).
4. Klik **+** untuk chat baru, **Stop** untuk menghentikan streaming.

Atau lewat Command Palette:

- `AgentWorkbench: Login (API Key)`
- `AgentWorkbench: Logout`
- `AgentWorkbench: Select Model`
- `AgentWorkbench: Refresh Usage`
- `AgentWorkbench: Set Gateway URL`
- `AgentWorkbench: New Chat`
- `AgentWorkbench: Show Workspace Context`
- `AgentWorkbench: Open Workspace File`
- `AgentWorkbench: Search Code`
- `AgentWorkbench: Show Diagnostics`
- `AgentWorkbench: Apply Response (Diff Review)`
- `AgentWorkbench: Run Terminal Command`
- `AgentWorkbench: Run Tests`

## Keamanan eksekusi lokal

- Terminal dijalankan **tanpa shell** (`shell: false`) dan menolak metacharacter (`; & | < > \` $()`).
- Binary harus ada di `agentworkbench.allowedCommands`.
- Setiap eksekusi/edit melewati **approval** (default `ask`); kebijakan dapat diubah per operasi.
- Environment disanitasi (tidak mewariskan API key/secret host).

## Settings

| Setting | Default | Deskripsi |
| --- | --- | --- |
| `agentworkbench.baseUrl` | `http://127.0.0.1:8000` | Base URL gateway |
| `agentworkbench.defaultModel` | `fast` | Model default (id `/v1/models` atau alias) |
| `agentworkbench.maxTokens` | `1024` | Token maksimum per balasan |
| `agentworkbench.stream` | `true` | Aktifkan streaming SSE |
| `agentworkbench.usageWindowHours` | `24` | Jendela usage |
| `agentworkbench.includeWorkspaceContext` | `true` | Sertakan workspace context ke chat |
| `agentworkbench.contextMaxChars` | `1500` | Batas karakter context |
| `agentworkbench.commandTimeoutSec` | `120` | Timeout perintah/test |
| `agentworkbench.allowedCommands` | allowlist default | Binary yang boleh dijalankan |
| `agentworkbench.approvals.terminal` | `ask` | Approval terminal |
| `agentworkbench.approvals.tests` | `ask` | Approval test runner |
| `agentworkbench.approvals.fileEdit` | `ask` | Approval edit file |

## Development

```bash
cd vscode-extension
npm install
npm run typecheck   # tsc --noEmit
npm run compile     # bundle ke dist/extension.js
npm run watch        # rebuild on change
```

Uji di VS Code: buka folder `vscode-extension` lalu **F5** (Extension Development Host). Pastikan gateway & API key valid.

## Packaging (VSIX / Marketplace)

```bash
npm run typecheck && npm run compile
npx vsce package            # menghasilkan agentworkbench-vscode-0.1.0.vsix
```

Publishing ke Marketplace (membutuhkan akun publisher & PAT):

```bash
npx vsce login <publisher>
npm run package
npx vsce publish
```

Catatan: ubah `publisher` pada `package.json` sesuai akun Marketplace Anda, dan tambahkan ikon PNG 128×128 (`media/icon.png`) bila ingin tampil optimal di halaman Marketplace.

## Lisensi

MIT — lihat `LICENSE`.