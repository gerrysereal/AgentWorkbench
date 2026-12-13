# AgentWorkbench — VS Code Extension

Integrasi native VS Code untuk **AgentWorkbench**: sidebar chat, streaming SSE, pemilihan model, autentikasi API key aman, dan tampilan usage.

## Fitur (MVP)

- **Sidebar chat** (Activity Bar → AgentWorkbench) dengan riwayat percakapan dalam sesi.
- **Streaming** balasan token-by-token via gateway `POST /v1/chat/completions` (`stream: true`).
- **Model selector** dari `GET /v1/models` (tersinkron dengan command `AgentWorkbench: Select Model`).
- **Autentikasi** API key disimpan di VS Code **SecretStorage** (tidak di settings/plaintext).
- **Usage display** dari `GET /v1/usage` (token, request, cache, biaya, sisa budget), auto-refresh tiap 60s.
- **Stop generation** (AbortController) dan **New Chat**.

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

## Settings

| Setting | Default | Deskripsi |
| --- | --- | --- |
| `agentworkbench.baseUrl` | `http://127.0.0.1:8000` | Base URL gateway |
| `agentworkbench.defaultModel` | `fast` | Model default (id `/v1/models` atau alias) |
| `agentworkbench.maxTokens` | `1024` | Token maksimum per balasan |
| `agentworkbench.stream` | `true` | Aktifkan streaming SSE |
| `agentworkbench.usageWindowHours` | `24` | Jendela usage |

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