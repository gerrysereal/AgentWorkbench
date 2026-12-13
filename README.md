# agent-platform (Agent Workbench)

Platform orkestrasi AI multi-domain untuk rekayasa perangkat lunak, DevSecOps, dan audit keamanan aplikasi web terautentikasi (*Authorized Web QA Security Auditing*). Dirancang dengan arsitektur isolasi kredensial *zero-leak*, eksekusi tool berbasis Model Context Protocol (MCP), **multi-provider LLM routing** dengan *fallback* otomatis, serta aturan kalibrasi pelaporan berbasis bukti aktual.

> **Handbook lengkap (awal–akhir): [`docs/HANDBOOK.md`](docs/HANDBOOK.md)**

---

## Arsitektur Sistem

Lima layanan diorkestrasi melalui Docker Compose:

```text
+-----------------------------------------------------------------------------+
| Web UI (React + TypeScript + Vite + Tailwind CSS)                           |
| - Domain Workspace  : Auto, Code, Database, Infra, DevSecOps, Office        |
| - Execution Mode    : auto, fast, deep, offensive                           |
| - + Auth Guard      : 3-Column Login Exchange & Header/Cookie Vault         |
+--------------------------------------+--------------------------------------+
                                       | HTTP / SSE (/v1/agent/run, /v1/agent/stream)
                                       v
+-----------------------------------------------------------------------------+
| agent-gateway (FastAPI / Python 3.12)                                       |
| - Multi-Provider LLM Registry & FallbackModel (OpenAI & Anthropic API)      |
| - Multi-Domain Prompt Router & Offensive QA Calibration Guardrails          |
| - Ephemeral Auth Metadata Injector (<ephemeral_auth> tanpa rahasia mentah)  |
| - Post-Turn Automatic Credential Revocation                                 |
| - Office RAG (vector store via pgvector)                                    |
+--------------------------------------+--------------------------------------+
                                       | Internal MCP + Bearer Auth Token
                                       v
+-----------------------------------------------------------------------------+
| mcp-hub / agent-mcp-hub (FastMCP / Python 3.12)                             |
| - auth_vault.py   : Origin-pinned TTL vault, Login Exchange, Set-Cookie     |
|                     Lifecycle & Flag Auditor, Anti-SSRF Guard               |
| - web_scanner.py  : Auth vs Anon AuthZ differential, CSP/CORS/Headers,      |
|                     Safe Method Lock (GET/HEAD/OPTIONS), Nuclei Runner      |
| - devsecops.py    : Full Repo Audit, Gitleaks, SAST Patterns, Trivy         |
| - db_policy.py    : SQL DDL Policy & Safety Validator                       |
| - FastEmbed       : Local ONNX Semantic Tool Router (volume cache persisten)|
+-----------------------------------------------------------------------------+
| postgres (pgvector) | redis (rate-limit & cache) | docker-socket-proxy      |
+-----------------------------------------------------------------------------+
```

## Fitur Utama

### 1. Multi-Domain & Execution Modes

- **Domain Workspace**: pemisahan konteks operasional untuk Auto, Code Engineering, Database, Infra/DevOps, DevSecOps, dan Office (RAG).
- **Mode Non-Offensive** (`auto`, `fast`, `deep`): inspeksi kode, pembuatan patch hemat token, validasi DDL database, audit repositori GitHub, dan pemeriksaan target web tunggal.
- **Mode Offensive QA** (`offensive`): rangkaian audit keamanan web menyeluruh (*full-chain*) untuk target QA berwenang — mencakup pemetaan permukaan serang, inspeksi bundle JavaScript, AuthZ differential (terautentikasi vs anonim), pengujian CORS/header/refleksi, dan pemindaian Nuclei terarah.

### 2. Ephemeral Auth Guard (Zero-Leak Credential Vault)

- **Isolasi Kredensial Penuh**: password, cookie sesi, dan token Bearer disimpan sementara di memori `mcp-hub` dan tidak pernah diteruskan ke konteks LLM, riwayat percakapan, atau teks laporan. Model hanya menerima *handle* referensi sementara (`auth_ref`), origin yang dikunci (`allowed_origin`), dan ringkasan metadata audit cookie.
- **Login Exchange 3 Kolom**: pertukaran kredensial langsung ke endpoint login target melalui `/internal/ephemeral-login` dengan pilihan identifier (email atau username) dan password. Mendukung penangkapan cookie (`Set-Cookie`) maupun token JSON (`access_token`, `accessToken`, `token`, `jwt`, `id_token`).
- **Header / Cookie Vault**: untuk target dengan alur SSO, OAuth, MFA, atau Captcha melalui injeksi manual header `Cookie` atau `Authorization`.
- **Proteksi Anti-SSRF & Auto-Revoke**: memblokir alamat loopback (`localhost`, `127.0.0.0/8`), domain internal (`.local`, `.internal`), dan jaringan privat (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`). Seluruh *handle* kredensial dicabut otomatis segera setelah satu siklus audit selesai atau saat TTL berakhir.
### 3. Audit Siklus Hidup & Flag Set-Cookie

- Mengevaluasi header `Set-Cookie` langsung dari respons POST login tanpa membocorkan nilai cookie ke model.
- Membedakan cookie aktif (`action=SET`) dengan cookie yang dihapus server (`action=CLEARED` via nilai kosong, `Max-Age<=0`, atau `Expires` 1970).
- Memeriksa keberadaan flag keamanan (`HttpOnly`, `Secure`, `SameSite`) beserta atribut `Path`, `Domain`, `Max-Age`, dan `Expires`.

### 4. Guardrail Non-Destruktif & Kalibrasi Laporan

- **Safe Method Lock**: `probe_web_endpoint` membatasi metode HTTP pada `GET`, `HEAD`, dan `OPTIONS` untuk mencegah mutasi data produksi/staging secara tidak sengaja.
- **Anti-Severity Inflation**: endpoint mutasi (`POST`, `PUT`, `DELETE`) yang hanya merespons `405 Method Not Allowed` saat diuji GET dipisahkan ke bagian *Coverage Gap / Perlu Uji Manual* dan dilarang dinaikkan menjadi temuan terverifikasi CRITICAL/HIGH/MEDIUM.
- **Anti-Spekulasi**: klaim framework atau runtime backend dilarang tanpa header atau fingerprint eksplisit.
- **Skenario Manual Bersih**: rekomendasi uji manual lanjutan (`curl`) menggunakan variabel lingkungan lokal operator tanpa mencantumkan *handle* `cred_*` yang sudah kedaluwarsa.

### 5. Multi-Provider LLM Routing & Fallback

- **Multi-provider, multi-key**: setiap provider (kompatibel OpenAI dan kompatibel Anthropic) memiliki `base_url` + `api_key` sendiri. Chain bisa mencampur provider dalam satu `FallbackModel`; bila model pertama gagal, otomatis dicoba yang berikutnya.
- **Diagnostics yang bisa ditindaklanjuti**: kegagalan tidak lagi dibungkus sebagai `All models from FallbackModel failed (3 sub-exceptions)`. Setiap sub-error dirangkum dengan HTTP status, nama model, dan hint penyebab (401/402/404/429/5xx/timeout/kuota habis).
- **Placeholder detection**: API key kosong/`dummy`/`CHANGE_ME` ditolak di awal dengan pesan jelas, bukan menghabiskan kuota fallback untuk request yang pasti gagal.

## Struktur Direktori

```text
agent-platform/
├── docker-compose.yml            # Orkestrasi gateway, mcp-hub, postgres, redis, docker-proxy
├── .env.example                  # Template konfigurasi environment
├── README.md                     # Dokumentasi platform dan changelog
├── gateway/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py                   # FastAPI gateway, SSE stream, prompt router, kalibrasi
│   ├── llm_providers.py          # Multi-provider registry, FallbackModel, error diagnostics
│   ├── check_llm.py              # Smoke test provider & chain (python check_llm.py [--dry])
│   ├── office_rag.py             # RAG router (upload, chunk, embed, retrieve via pgvector)
│   ├── rbac.py                   # RBAC policies, domain & mode enforcement
│   └── tenants.py                # Multi-tenant auth, API keys, budget & rate-limit
├── mcp_servers/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── server.py                 # FastMCP server & internal vault endpoints
│   ├── auth_vault.py             # Ephemeral vault, Login Exchange, Set-Cookie auditor
│   ├── web_scanner.py            # Web target auditor, AuthZ differential, Nuclei wrapper
│   ├── devsecops.py              # Full repo audit, Gitleaks, Trivy, SAST patterns
│   └── db_policy.py              # Validasi kebijakan SQL DDL
└── web/
    ├── package.json
    ├── tsconfig.json
    ├── vite.config.ts
    └── src/
        ├── App.tsx              # Antarmuka SPA React + TypeScript + Tailwind CSS
        ├── api.ts               # Klien fetch/SSE ke gateway
        ├── types.ts
        └── components/          # Sidebar, InspectorPanel, MarkdownView, LoginGate
```
## Konfigurasi Environment (.env)

Siapkan file `.env` pada root direktori sebelum menjalankan container (lihat `.env.example`).

| Variabel | Wajib | Deskripsi |
| --- | --- | --- |
| `LLM_API_KEY` | Ya\* | API key provider default (endpoint kompatibel OpenAI `/v1/chat/completions`) |
| `LLM_BASE_URL` | Ya\* | Base URL endpoint kompatibel OpenAI |
| `ANTHROPIC_API_KEY` | Tidak | API key provider Anthropic-compatible (native `/v1/messages`) |
| `ANTHROPIC_BASE_URL` | Tidak | Base URL provider Anthropic-compatible |
| `LLM_PROVIDERS` | Tidak | JSON array provider tambahan (multi-key, satu key per provider) |
| `MCP_AUTH_TOKEN` | Ya | Token rahasia komunikasi internal agent-gateway ke mcp-hub |
| `GATEWAY_API_KEY` | Ya | API key admin untuk akses SPA/Workbench |
| `DATABASE_URL` | Opsional | Koneksi PostgreSQL untuk penyimpanan sesi/metadata |
| `DATABASE_RO_URL` | Opsional | Koneksi read-only untuk inspeksi skema database |
| `ROUTER_MODELS` / `WORKER_MODELS` / `FAST_MODELS` / `CODE_MODELS` / `OFFENSIVE_MODELS` | Opsional | Chain model per peran; mendukung prefix provider |

\* Minimal satu provider harus terkonfigurasi. Jika `LLM_API_KEY` kosong, gateway tetap berjalan tetapi setiap request dibalas pesan diagnostik yang jelas (bukan error 500 generik).

### Multi-provider & multi-key

Setiap entri chain dapat menunjuk provider tertentu dengan format `<provider>:<model>`. Nama provider yang dikenali: `default` (dari `LLM_BASE_URL`), `anthropic` (dari `ANTHROPIC_BASE_URL`), dan nama apa pun yang dideklarasikan di `LLM_PROVIDERS`.

```dotenv
LLM_BASE_URL=https://buatsimpel.id/v1
LLM_API_KEY=sk-...

LLM_PROVIDERS=[{"name":"openrouter","kind":"openai","base_url":"https://openrouter.ai/api/v1","api_key":"sk-or-..."},
               {"name":"bedrock","kind":"anthropic","base_url":"https://api.bedrock.com.de","api_key":"sk-ant-..."}]

# Chain bisa mencampur provider; bila model pertama gagal, otomatis fallback ke berikutnya
ROUTER_MODELS=default:deepseek-v4-flash,openrouter:meta-llama/llama-3-70b
WORKER_MODELS=default:deepseek-v4-pro,bedrock:claude-sonnet-4-5
```

Verifikasi konfigurasi provider dan chain tanpa membuka Workbench:

```bash
docker exec agent-gateway python check_llm.py --dry   # hanya cek konfigurasi (tanpa request)
docker exec agent-gateway python check_llm.py         # kirim 1 request per chain
```

Status provider juga tersedia di `GET /health` pada field `providers` (`api_key` selalu dimask, mis. `sk-q...8d01`).

## Instalasi & Menjalankan Layanan

### Prasyarat

- Docker dan Docker Compose v2
- Node.js 22+ (untuk build SPA secara lokal; dapat digantikan container `node:22-alpine`)

### Build dan Start

```bash
# 1. Build frontend SPA
cd web
npm install
npm run build
cd ..

# 2. Build dan jalankan layanan backend + MCP Hub
docker compose up -d --build

# 3. Verifikasi status layanan
docker compose ps
```

Akses `http://localhost:8000` lalu login dengan `GATEWAY_API_KEY`.

> Setelah mengubah `.env`, **wajib recreate** gateway agar env baru dimuat:
> `docker compose up -d --force-recreate agent-gateway`

## Daftar Endpoint & MCP Tools

### Endpoint Publik (agent-gateway)

| Metode | Path | Deskripsi |
| --- | --- | --- |
| `GET` | `/health` | Status gateway, daftar provider LLM, dan chain model |
| `POST` | `/v1/agent/run` | Eksekusi non-streaming (mengembalikan JSON lengkap) |
| `POST` | `/v1/agent/stream` | Eksekusi streaming via Server-Sent Events |
| `GET` | `/v1/sessions` | Daftar sesi milik user |
| `GET` | `/v1/sessions/{id}/messages` | Riwayat pesan sesi |
| `DELETE` | `/v1/sessions/{id}` | Hapus sesi |
| `GET` | `/v1/me` | Profil & budget user saat ini |
| `GET` | `/v1/admin/stats` | Statistik audit per domain (admin) |
| `GET` / `POST` | `/v1/admin/users` | Manajemen user & API key (admin) |
| `GET` / `POST` / `DELETE` | `/v1/knowledge/documents` | Manajemen dokumen Office RAG |

### Internal Vault Endpoints (mcp-hub)

- `POST /internal/ephemeral-auth` — menyimpan header `Cookie`/`Authorization` terikat origin ke vault sementara.
- `POST /internal/ephemeral-login` — menjalankan pertukaran login ke target, mengaudit header `Set-Cookie`, dan mengembalikan `auth_ref` + `cookie_audit`.
- `DELETE /internal/ephemeral-auth/{auth_ref}` — mencabut *handle* kredensial sebelum TTL berakhir.
- `POST /internal/embed` — embedding teks via FastEmbed (untuk RAG & tool routing).

### MCP Tools

- `audit_github_repo` / `list_repo_files` / `search_repo_code` / `read_repo_file` — audit rahasia (Gitleaks), dependensi (Trivy), pola SAST, dan eksplorasi repo publik.
- `audit_web_target` — analisis menyeluruh target web: TLS, CSP, security headers, sensitive paths, inspeksi chunk JS, dan cookie.
- `probe_web_endpoint` — uji aktif non-destruktif (`methods`, `cors`, `reflection`, `headers`, `authz` differential Auth vs Anon).
- `run_nuclei_scan` — pemindaian template Nuclei terarah berdasarkan profil target (`quick`, `api`, `cve`).
- `validate_sql_schema` — validasi keamanan dan kepatuhan skema DDL SQL.

## Panduan Operasional: Audit Keamanan Terautentikasi

1. Buka `http://localhost:8000`, buat sesi baru, pilih domain **DevSecOps**, dan atur mode eksekusi ke **offensive**.
2. Buka panel **+ Auth Guard**:
   - **Tab Login Exchange**: masukkan URL endpoint login target (mis. `https://target-qa.example/api/auth/login`), pilih jenis identifier (email atau username), masukkan kredensial akun uji QA, lalu simpan hingga status berubah **Auth Guard: ON**.
   - **Tab Header / Cookie**: gunakan apabila target memakai SSO, OAuth, atau memerlukan injeksi cookie/Bearer manual.
3. Kirim prompt audit yang mencakup ruang lingkup evaluasi:

```text
Lakukan authenticated security audit pada https://<DOMAIN_TARGET>/ dengan fokus:
1. Evaluasi flag keamanan cookie sesi dari metadata login_set_cookie_audit pada blok ephemeral_auth.
2. Uji AuthZ differential (Auth vs Anon) pada endpoint identitas (mis. /api/auth/me).
3. Uji IDOR/BOLA read-only (GET) dengan membandingkan resource milik akun uji terhadap ID akun lain.
4. Masukkan endpoint mutasi (POST/PUT/DELETE) yang hanya merespons 405 ke bagian Coverage Gap,
   jangan dinaikkan menjadi temuan terverifikasi.
```

4. Tindak lanjuti daftar *Coverage Gap* (endpoint mutasi, rate limiting, session revocation) menggunakan pengujian manual terisolasi di luar guard read-only.

## Production & CI

- **CI**: `.github/workflows/ci.yml` — syntax check, unit test backend (gateway + mcp-hub), typecheck & build ekstensi VS Code.
- **Healthcheck**: Docker Compose memeriksa `gateway /health` dan `mcp-hub /health` (dengan token internal); gateway menunggu `mcp-hub` healthy.
- **Backup / restore**: `scripts/backup.sh` (pg_dump → `.sql.gz`, opsi `INCLUDE_WORKSPACE=1`) dan `scripts/restore.sh <file>`.
- **Release**: `scripts/build-release.sh` (syntax check, VSIX, docker build).
- **Versi**: `APP_VERSION` gateway dan `web/package.json` diselaraskan (2.16.0).

## MCP Hybrid Integration

Selain mount builtin di `mcp-hub`, gateway menyediakan **MCP registry** untuk server eksternal:

- **Remote (StreamableHTTP)** dan **local (stdio)** MCP server, dikelola admin via `/v1/mcp/servers`.
- **Lifecycle**: enable/disable, status terakhir, test koneksi, discovery tool (`/v1/mcp/servers/{id}/tools`, `/v1/mcp/tools`).
- **Permission**: `allowed_roles` + `allowed_tools` per server; role non-admin hanya melihat server yang diizinkan.
- **Credentials** dienkripsi at-rest (`MCP_CREDENTIALS_KEY`); tidak pernah dikembalikan lewat API.
- **Observability**: `GET /v1/mcp/events` (discovery + `tools/call` dari mcp-hub).
- Attach server eksternal ke run via `mcp_servers: ["server_id", ...]` pada `POST /v1/agent/run|stream`.

## VS Code Extension

Ekstensi native ada di `vscode-extension/` (TypeScript + WebviewView). Fitur MVP: sidebar chat, streaming SSE, model selector, autentikasi API key via SecretStorage, usage display, dan fondasi packaging VSIX/Marketplace. Sejak 0.2.0 ekstensi juga menyediakan **Local Coding Execution**: workspace context, file reader/code search, diagnostics, diff-reviewed file editing, terminal executor ber-allowlist tanpa shell, test runner, dan approval manager.

```bash
cd vscode-extension
npm install
npm run typecheck && npm run compile
../scripts/package-vsix.sh   # VSIX + SHA256 di artifacts/
```

Ekstensi memakai endpoint gateway: `GET /v1/models`, `POST /v1/chat/completions` (SSE), dan `GET /v1/usage`. Login diverifikasi terhadap `/v1/models` sebelum API key disimpan.

## Billing & Marketplace (Phase 11)

**Centralized billing & quota** — akun billing per tenant (`billing_accounts`) dengan plan `free|pro|team|unlimited`, kuota token & biaya bulanan, saldo, dan ledger top-up. Kuota diperiksa sebelum `run`/`chat`/`responses`; pelanggaran menghasilkan **HTTP 402**. Admin mengelola plan/top-up; user melihat akun sendiri.

- `GET /v1/billing/account|quota|dashboard?days=|analytics?days=|ledger`
- `POST /v1/billing/topup` dan `POST /v1/billing/plan` (admin)
- **Cost dashboard**: seri harian token/biaya, pemakaian per mode (`platform` vs `byok`), top model/domain, breakdown provider/model/domain.

**BYOK (Bring Your Own Key)** — kredensial provider per user disimpan terenkripsi (Fernet, `MCP_CREDENTIALS_KEY`). Bila prefix model cocok (`model_prefix`), request chat/responses memakai key user dan dicatat `billing_mode=byok` (tidak membebani kuota platform). Respons API hanya mengembalikan key ter-mask.

- `GET/POST /v1/byok`, `DELETE /v1/byok/{key_id}`

**Marketplace & private release** — `scripts/package-vsix.sh` membuat VSIX + SHA256 di `artifacts/`; `scripts/publish-marketplace.sh` mempublikasikan via `vsce` (`VSCE_PAT`). Kebijakan kompatibilitas/update ada di `vscode-extension/MARKETPLACE.md`.

## Advanced Workbench (Phase 12)

- **Visual workflow builder** — `GET /workbench` (UI mandiri: workflow builder, benchmark lab, cost dashboard, tasks) + API `GET/POST /v1/workflows`, `GET/DELETE /v1/workflows/{id}`, `POST /v1/workflows/{id}/run`. Step divalidasi DAG (`depends_on`, deteksi siklus) dan dieksekusi berurutan dengan konteks hasil sebelumnya — mendukung pola **multi-agent coding** (planner → coder → reviewer).
- **Benchmark Lab** — dataset kasus (`prompt`, `expect[]`, `model`) via `/v1/benchmarks`; run menghasilkan skor lulus/gagal dan riwayat (`/v1/benchmarks/{id}/runs`).
- **Project indexing (semantic)** — `POST /v1/project/index` (file `{path, content}` → chunk + embedding mcp-hub → `project_index` pgvector), `GET /v1/project/search?q=`, `GET /v1/project/context?q=` (blok konteks siap-inject), `GET /v1/project/stats`, `DELETE /v1/project/index`.
- **Advanced context optimization** — `project_context` mengembalikan chunk terdekat + sumber; ekstensi menyediakan command **Copy Project Context** untuk menyuntikkan konteks ke prompt.
- **Background tasks** — `POST /v1/tasks` (`workflow|benchmark|index`) diproses worker in-process (klaim `FOR UPDATE SKIP LOCKED`), status via `GET /v1/tasks/{id}`, batal via `POST .../cancel`; workflow/benchmark dapat dijalankan background (`background: true`).

## Riwayat Pengembangan (Changelog)

### v2.18 — Billing & Advanced Workbench

- **Billing**: plan/kuota bulanan, ledger top-up, cek kuota (402), dashboard biaya + analytics provider/model/domain, pemisahan hybrid `platform` vs `byok`.
- **BYOK**: kredensial per user terenkripsi, routing otomatis berdasarkan `model_prefix`, fallback ke platform.
- **Marketplace**: `package-vsix.sh`, `publish-marketplace.sh`, `MARKETPLACE.md` (checklist publik, VSIX privat + checksum, kebijakan kompatibilitas/update).
- **Workbench**: workflow DAG + eksekusi multi-step, Benchmark Lab, project indexing + semantic search/context (pgvector), background task worker, halaman visual `/workbench`.
- **Extension 0.3.0**: index workspace, semantic search, copy project context, cek kompatibilitas `/health` (min gateway 2.18.0).
- Versi: gateway & web **2.18.0**, extension **0.3.0**.

### v2.16 — Production Hardening & Deployment

- **CI**: GitHub Actions (`.github/workflows/ci.yml`) untuk unit test backend (gateway + mcp-hub) dan typecheck/build ekstensi.
- **Dependency test minimal**: `requirements-test.txt` (tanpa dependency berat) untuk pipeline cepat.
- **Healthcheck Compose**: gateway `/health` dan mcp-hub `/health` (token), gateway menunggu mcp-hub healthy.
- **Backup/restore**: `scripts/backup.sh` (pg_dump gzip, opsi workspace) dan `scripts/restore.sh`.
- **Release script**: `scripts/build-release.sh` (syntax check + VSIX + docker build).
- **Version alignment**: `APP_VERSION` gateway dan `web/package.json` → **2.16.0**.

### v2.15 — Observability, Evaluation & Governance

- **Metrics**: `GET /v1/metrics` (Prometheus text) — LLM requests/tokens/cost, audit status, run states, semantic cache, MCP tool events.
- **Overview dashboard data**: `GET /v1/admin/overview?hours=` (usage, cache hit, audit, runs, MCP, server count).
- **Audit governance**: `GET /v1/admin/audit/export?format=json|csv&hours=&limit=` dan `POST /v1/admin/audit/prune?days=` (retensi data).
- **Policy view**: `GET /v1/admin/policies` (RBAC matrix, approval, cache, runtime limits).
- **Evaluation harness**: `gateway/eval.py` (golden-set via chat completions, skor lulus/gagal) + unit test observability.

### v2.14 — MCP Hybrid Integration

- **MCP registry**: tabel `mcp_servers` (builtin + remote `http` + local `stdio`), 8 server builtin di-seed otomatis dari mount mcp-hub.
- **Remote MCP connector**: StreamableHTTP ke server MCP eksternal; **local MCP client**: stdio (`command` + `args` + `env`) via pydantic-ai.
- **Server lifecycle**: `enable`/`disable` + status `last_status`/`last_checked_at`; server builtin tidak dapat diubah/dihapus via API.
- **Tool discovery**: `list_tools` per server & agregat, difilter oleh `allowed_tools` dan role.
- **Permission management**: `allowed_roles` per server + `allowed_tools`; manajemen registry admin-only; role lain hanya melihat server yang diizinkan.
- **Credential management**: header/env dienkripsi Fernet (`MCP_CREDENTIALS_KEY`, fallback `VAULT_ENCRYPTION_KEY`); respons hanya mengembalikan nama header/env, bukan nilainya.
- **Tool observability**: tabel `mcp_tool_events` — event discovery dari gateway dan pemanggilan `tools/call` dari mcp-hub (actor, server, tool, status, durasi).
- Endpoint: `GET/POST /v1/mcp/servers`, `DELETE /v1/mcp/servers/{id}`, `POST .../{id}/enable|disable|test`, `GET .../{id}/tools`, `GET /v1/mcp/tools`, `GET /v1/mcp/events`; `AgentRunRequest.mcp_servers` untuk melampirkan server eksternal ke run.

### v2.13 — VS Code API Foundation

- **Models API**: `GET /v1/models` (+ alias `/models`) dan `GET /v1/models/{id}` (OpenAI-style) dari catalog chain terkonfigurasi.
- **Chat Completions compatibility**: `POST /v1/chat/completions` (non-stream + SSE `chat.completion.chunk` + `[DONE]`), auth via `Authorization: Bearer` atau `X-API-Key`.
- **Responses compatibility**: `POST /v1/responses` (non-stream + SSE `response.output_text.delta` / `response.completed`).
- **Agent API**: `GET /v1/agent/runs`, `GET /v1/agent/runs/{id}`, `POST /v1/agent/runs/{id}/cancel` (cancel flag via Redis; dieksekusi pada loop multi-langkah/stream).
- **Approval API**: `POST/GET /v1/approvals`, `/{id}/approve`, `/{id}/deny`; mode offensive wajib `approval_id` approved (env `APPROVAL_REQUIRED_OFFENSIVE`).
- **Usage API**: `GET /v1/usage?hours=&user_id=` (token, request, cache hit, biaya, budget).
- **API key lifecycle**: tabel `gateway_api_keys` + `POST/GET /v1/keys`, `/{id}/rotate`, `DELETE /{id}` (self-service, admin lintas user) memakai hash SHA-256.

### v2.12 — Agent Runtime Evolution

- **Execution lifecycle**: tabel `agent_runs` mencatat state `planned → executing → completed/failed/cancelled` beserta rencana langkah; `run_id` tersimpan di audit log dan dikembalikan di respons/SSE.
- **Persistent memory**: endpoint `/v1/memory` (GET/POST/DELETE, tenant-scoped) menyimpan catatan lintas sesi; blok `<memory>` otomatis disuntikkan ke konteks run.
- **Planner & task decomposition**: `_plan_task` (LLM JSON → fallback heuristik) memecah tugas multi-langkah; dibatasi `MAX_PLAN_STEPS`.
- **Bounded multi-agent execution**: worker per langkah secara berurutan dengan recovery (retry 1x pada error upstream) dan self-check kualitas output.
- **Tool permission enforcement**: matriks tool per role di `mcp_servers/tool_permissions.py`; gateway meneruskan `X-Role`, mcp-hub menolak tool yang tidak diizinkan role.
- **Evaluation & recovery**: `assess_output_quality` (quality gate 0-100) memicu perbaikan jawaban bermasalah; status `recovered` dicatat.

### v2.11 — Token Optimization

- **Intelligent Model Router**: pemilihan tier model (`offensive`/`code`/`worker`/`fast`) berbasis domain, mode, dan sinyal kompleksitas tugas (panjang teks, konteks, marker kode, kata kunci keamanan); keputusan routing tersedia di respons/SSE.
- **Context compression & pruning**: kompresi deterministik konteks (`CONTEXT_MAX_CHARS`) dan pemangkasan riwayat per budget karakter agar hemat token tanpa kehilangan pesan terbaru.
- **Semantic cache dengan tenant isolation**: jawaban disimpan di `semantic_cache` (pgvector) dengan scope `owner_id + domain + mode`, threshold kemiripan, TTL, dan penghitung hit; hanya untuk jalur advisory tanpa tool/kredensial.
- **Tool output compression**: output tool MCP dikompres (ANSI/kontrol dihapus, duplikat berurutan dihapus, pangkas head+tail) sebelum masuk konteks LLM.
- **Quality evaluation**: `gateway/benchmark.py` mengevaluasi akurasi router heuristik terhadap dataset internal (7/7 benar) dan opsi `--live`.
- **Cost tracking**: estimasi biaya USD per event LLM via `MODEL_PRICING_JSON`, termasuk jumlah attempt dan status fallback model (`cost_usd`, `attempt`, `fallback_used`).

### v2.10 — Reliability & Usage Accounting

- Atomic budget reservation (`reserve_tokens`/`settle_tokens`) di Redis mencegah run paralel melewati kuota token harian; sisa reservasi dilepas, kelebihan usage ditagihkan saat settle.
- Event usage LLM terpadu di tabel `llm_usage_events` (stage `router`/`worker`) dan observability RAG di tabel `rag_events` (jumlah chunk, embed_ms, retrieve_ms).
- Endpoint `/ready` memeriksa database, redis, mcp-hub, dan provider LLM; `/health` tetap ringan tanpa call eksternal.
- Lifecycle SSE eksplisit (`budget_reserved`, `auth_guard_minted`, `rag_prefetched`) serta pencatatan status `cancelled` (klien memutus koneksi) dan `timeout`.
- Tool call tracking dari riwayat pesan agent: daftar `tool_calls` disimpan pada `agent_audit_logs` dan dikembalikan pada respons/`done` event; `AGENT_RUN_TIMEOUT` membatasi eksekusi non-streaming.

### v2.9 — Multi-Provider LLM Routing & Diagnostics

- Membangun `gateway/llm_providers.py`: registry multi-provider/multi-key untuk endpoint kompatibel OpenAI maupun Anthropic-native, dengan deteksi placeholder API key dan `_UnavailableModel` yang gagal cepat dengan pesan jelas.
- Menambahkan `gateway/check_llm.py`: smoke test provider & chain (`--dry` untuk cek konfigurasi tanpa request jaringan).
- Mengganti pesan error generik `All models from FallbackModel failed (3 sub-exceptions)` menjadi ringkasan per-model dengan HTTP status, nama model, dan hint penyebab (401/402/404/429/5xx/timeout/kuota habis); endpoint `run` membalas 502 dan `stream` mengirim `event: error` yang bisa ditindaklanjuti.
- `model_used` kini melaporkan model yang benar-benar menjawab (bukan model pertama di chain); `reasoning_effort` hanya dikirim ke provider yang kompatibel OpenAI.
- `/health` menampilkan status provider (key dimask); log ringkasan provider saat startup; HTTP client ditutup saat shutdown.
- Menambahkan extra `anthropic` pada `pydantic-ai-slim`, meneruskan `LLM_PROVIDERS` di `docker-compose.yml`, dan mendokumentasikan multi-provider di `.env.example`/README.
- Memperbaiki bug sintaks JSX di `web/src/App.tsx` (`? null ) : (` → `? null : (`) yang membuat `npm run build` gagal; blok error diberi `whitespace-pre-line`.

### v2.8 — Login Exchange, Cookie Lifecycle Audit & Calibration Hardening

- Menambahkan endpoint internal `/internal/ephemeral-login` dan form Login Exchange 3 kolom di Web UI.
- Mengimplementasikan `_audit_login_set_cookies` di `mcp_servers/auth_vault.py` untuk mengaudit flag cookie dan membedakan aksi `SET` vs `CLEARED`.
- Meneruskan metadata `login_set_cookie_audit` ke jalur non-streaming maupun streaming di `gateway/main.py`.
- Memperketat aturan kalibrasi pada `OFFENSIVE_MODE_ADDENDUM` untuk mencegah inflasi severity pada endpoint 405.

### v2.7 — Ephemeral Auth Guard & Zero-Leak Vault

- Membangun `mcp_servers/auth_vault.py` dengan kredensial sementara berbasis TTL, penguncian origin, anti-SSRF, dan pencabutan otomatis pasca-eksekusi.
- Menambahkan drawer **+ Auth Guard** di Web UI.

### v2.5 — Active Web QA & Offensive Mode

- Menambahkan `mcp_servers/web_scanner.py` (`audit_web_target`, `probe_web_endpoint`, `run_nuclei_scan`).
- Mengimplementasikan AuthZ differential, analisis CSP/CORS/header, inspeksi chunk JS, dan kunci metode non-destruktif.

### v2.0 — MCP Hub & Local Semantic Tooling

- Memisahkan eksekusi tool ke container `agent-mcp-hub` berbasis FastMCP dengan autentikasi token bearer internal.
- Menambahkan pemindai DevSecOps, validator DDL database (`db_policy.py`), dan routing tool lokal berbasis FastEmbed.

### v1.0 — Core Gateway & Multi-Domain Workspace

- Inisialisasi `agent-gateway` berbasis FastAPI dengan dukungan Server-Sent Events (SSE) streaming.
- Membangun antarmuka pengguna berbasis React, TypeScript, dan Tailwind CSS dengan manajemen sesi dan pemilih domain.

## Catatan Penggunaan & Kepatuhan

Seluruh fitur Active Web QA dan Offensive Mode pada platform ini ditujukan secara eksklusif untuk pengujian keamanan yang memiliki izin tertulis pada sistem milik sendiri atau lingkungan QA yang berwenang.