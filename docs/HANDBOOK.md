# AgentWorkbench — Handbook

Panduan lengkap dari nol sampai operasional: instalasi, konfigurasi, API, runtime agent, MCP hybrid, ekstensi VS Code, observability, keamanan, dan troubleshooting.

Versi dokumen: 2.16.0 (Phase 10).

---

## 1. Ringkasan

AgentWorkbench adalah platform orkestrasi AI multi-domain untuk rekayasa perangkat lunak, DevSecOps, database, infra, dan knowledge base. Fitur utama:

- **Multi-domain workspace**: `code`, `database`, `infra`, `devsecops`, `office`.
- **Mode eksekusi**: `auto`, `fast`, `deep`, `offensive`.
- **Multi-provider LLM routing** + fallback + diagnostics.
- **Token optimization**: intelligent router, kompresi konteks, pruning riwayat, semantic cache (tenant-scoped), kompresi output tool, cost tracking.
- **Reliability**: atomic budget reservation, usage events, RAG observability, readiness gate, run lifecycle, cancellation.
- **Runtime evolution**: planner & task decomposition, bounded multi-agent, persistent memory, quality self-check/recovery, tool permission.
- **Integrasi API**: OpenAI-compatible models/chat/responses + SSE, agent runs, approvals, usage, API key lifecycle.
- **MCP hybrid**: registry server builtin/remote/local, discovery, lifecycle, permission, encrypted credentials, tool observability.
- **VS Code extension**: sidebar chat, streaming, model selector, usage, local coding (workspace context, search, diagnostics, diff-reviewed edits, terminal, tests, approvals).
- **Operasional**: CI, healthcheck, backup/restore, release script.

## 2. Arsitektur

```
 VS Code Extension / Web UI / REST client
              │  HTTP + SSE
              ▼
        agent-gateway (FastAPI :8000)
        - auth/RBAC/budget, routing, planner, cache
        - compat API, MCP registry, metrics
              │  MCP + Bearer (internal)
              ▼
        mcp-hub (FastMCP :8001)
        - builtin tools, ephemeral vault, tool permissions
              │
     ┌────────┼─────────┐
  postgres   redis   docker-proxy
  (pgvector) (rate/  (read-only
             budget)  docker API)
```

Lima layanan Docker Compose: `agent-gateway`, `mcp-hub`, `postgres` (pgvector), `redis`, `docker-proxy`.

## 3. Prasyarat

- Docker + Docker Compose v2.
- Node.js 22+ (build SPA / ekstensi).
- Provider LLM kompatibel OpenAI (`/v1/chat/completions`) dan/atau Anthropic-compatible.

## 4. Instalasi & Menjalankan

```bash
cd /home/aiko/agent-platform
cp .env.example .env      # lalu isi nilai rahasia
# build SPA
cd web && npm install && npm run build && cd ..
# jalankan semua layanan
docker compose up -d --build
docker compose ps
```

Verifikasi:

```bash
curl -s http://127.0.0.1:8000/health
curl -s http://127.0.0.1:8000/ready      # 200 bila DB/Redis/mcp-hub/provider siap
```

Setelah mengubah `.env`:

```bash
docker compose up -d --force-recreate agent-gateway
```

Smoke test provider/chain:

```bash
docker exec agent-gateway python check_llm.py --dry
docker exec agent-gateway python check_llm.py
```

## 5. Konfigurasi Environment (ringkas)

| Variabel | Wajib | Keterangan |
| --- | --- | --- |
| `POSTGRES_USER/PASSWORD/DB` | Ya | Database utama |
| `GATEWAY_API_KEY` | Ya | API key admin utama |
| `MCP_AUTH_TOKEN` | Ya | Token internal gateway ↔ mcp-hub (fail-closed bila kosong) |
| `LLM_BASE_URL` / `LLM_API_KEY` | Ya* | Provider default OpenAI-compatible |
| `ANTHROPIC_BASE_URL` / `ANTHROPIC_API_KEY` | Tidak | Provider Anthropic-compatible |
| `LLM_PROVIDERS` | Tidak | JSON array provider tambahan |
| `ROUTER/WORKER/FAST/CODE/OFFENSIVE_MODELS` | Tidak | Chain model per peran (`provider:model`) |
| `DEFAULT_REASONING_EFFORT`, `DEEP_REASONING_EFFORT` | Tidak | `none/low/...` |
| `MAX_HISTORY_TURNS` | Tidak | Jumlah turn riwayat (default 3) |
| `AGENT_RUN_TIMEOUT` | Tidak | Timeout run non-streaming (detik, 600) |
| `MAX_PLAN_STEPS` | Tidak | Batas langkah planner (5) |
| `SELF_CHECK_ENABLED`, `QUALITY_MIN_SCORE` | Tidak | Quality gate & retry |
| `MEMORY_MAX_CHARS` | Tidak | Batas blok memori (2000) |
| `APPROVAL_REQUIRED_OFFENSIVE` | Tidak | Wajib approval untuk mode offensive (true) |
| `SEMANTIC_CACHE_ENABLED/TTL_SEC/THRESHOLD` | Tidak | Cache semantik |
| `CONTEXT_MAX_CHARS` | Tidak | Batas konteks (8000) |
| `MODEL_PRICING_JSON` | Tidak | Harga per 1M token untuk cost tracking |
| `VAULT_ENCRYPTION_KEY` | Tidak | Kunci Fernet vault kredensial |
| `MCP_CREDENTIALS_KEY` | Tidak | Kunci enkripsi kredensial MCP (fallback ke vault key) |

\* minimal satu provider harus dikonfigurasi; bila kosong gateway tetap hidup dan membalas diagnostik, bukan 500.

## 6. Autentikasi & RBAC

- Header: `X-API-Key: <key>` **atau** `Authorization: Bearer <key>`.
- Role: `admin`, `dba_ro`, `secops`, `qa`, `viewer` (lihat `GET /v1/admin/policies`).
- Admin utama memakai `GATEWAY_API_KEY`; user lain dibuat admin via `POST /v1/admin/users` atau key lifecycle.
- API key lifecycle: `POST/GET /v1/keys`, `POST /v1/keys/{id}/rotate`, `DELETE /v1/keys/{id}` (hash SHA-256, raw key hanya sekali).
- Rate limit RPM + budget token harian (Redis, atomic reservation).

## 7. API Gateway

### 7.1 Core & status

| Metode | Path | Keterangan |
| --- | --- | --- |
| GET | `/health` | Status ringan + versi + provider |
| GET | `/ready` | Readiness DB/Redis/mcp-hub/provider (200/503) |
| GET | `/docs` | OpenAPI UI |

### 7.2 Agent runtime

| Metode | Path | Keterangan |
| --- | --- | --- |
| POST | `/v1/agent/run` | Eksekusi non-streaming (JSON) |
| POST | `/v1/agent/stream` | Eksekusi streaming SSE (`status`, `lifecycle`, `meta`, `delta`, `done`, `error`) |
| GET | `/v1/sessions` | Daftar sesi milik user |
| GET | `/v1/sessions/{id}/messages` | Riwayat pesan |
| DELETE | `/v1/sessions/{id}` | Hapus sesi |
| GET | `/v1/agent/runs` | Daftar run (lifecycle) |
| GET | `/v1/agent/runs/{id}` | Detail run + plan + state |
| POST | `/v1/agent/runs/{id}/cancel` | Set cancel flag (diproses pada loop multi-langkah/stream) |

`POST /v1/agent/run` body utama: `domain`, `mode`, `task`, `session_id`, `context_data`, `use_tools`, `auth_header`/`login_url`/`login_payload` (Auth Guard), `approval_id` (offensive), `mcp_servers` (id registry).
Respons memuat `output`, `routing`, `cache`, `token_usage`, `tool_calls`, `cost_usd`, `fallback`, `recovered`, `run_id`, `steps`, `budget`.

### 7.3 OpenAI / VS Code compatible

| Metode | Path | Keterangan |
| --- | --- | --- |
| GET | `/v1/models` (+ `/models`) | Daftar model (OpenAI-style) |
| GET | `/v1/models/{id}` | Detail model |
| POST | `/v1/chat/completions` | Chat completions (JSON atau SSE `chat.completion.chunk` + `[DONE]`) |
| POST | `/v1/responses` | Responses API (JSON atau SSE `response.output_text.delta`/`response.completed`) |
| GET | `/v1/usage?hours=&user_id=` | Token/request/cache/biaya/budget |

Compat chat tidak memakai MCP tool (jalur aman). Gunakan `/v1/agent/*` untuk tool-aware.

### 7.4 Approval, policy, keys, memory

| Metode | Path | Keterangan |
| --- | --- | --- |
| POST/GET | `/v1/approvals` | Buat/daftar approval (pending/approved/denied, TTL 300s) |
| POST | `/v1/approvals/{id}/approve` / `deny` | Keputusan approval |
| POST/GET | `/v1/keys`; POST `/{id}/rotate`; DELETE `/{id}` | API key lifecycle |
| GET/POST/DELETE | `/v1/memory` (+ `/{key}`) | Memori persisten tenant |
| GET | `/v1/me` | Profil & budget user |
| GET/POST/PATCH/DELETE | `/v1/admin/users...` | Manajemen user (admin) |

Mode `offensive` memerlukan `approval_id` berstatus approved (kecuali `APPROVAL_REQUIRED_OFFENSIVE=false`).

### 7.5 Knowledge RAG

| Metode | Path |
| --- | --- |
| GET | `/v1/knowledge/documents` |
| POST | `/v1/knowledge/upload` |
| DELETE | `/v1/knowledge/documents/{id}` |

Scope: `global` (admin) atau personal; retrieval selalu menyertakan `global` + milik user.

### 7.6 MCP registry

| Metode | Path | Keterangan |
| --- | --- | --- |
| GET | `/v1/mcp/servers` | Daftar server (difilter role) |
| POST | `/v1/mcp/servers` | Upsert server (admin) |
| DELETE | `/v1/mcp/servers/{id}` | Hapus (non-builtin) |
| POST | `/v1/mcp/servers/{id}/enable` / `disable` | Lifecycle |
| POST | `/v1/mcp/servers/{id}/test` | Test koneksi + discovery |
| GET | `/v1/mcp/servers/{id}/tools` | Discovery tool server |

### 7.7 Observability & admin

| Metode | Path | Keterangan |
| --- | --- | --- |
| GET | `/v1/metrics` | Prometheus text (admin) |
| GET | `/v1/admin/overview?hours=` | Ringkasan usage/runs/MCP (admin) |
| GET | `/v1/admin/audit/export?format=json\|csv&hours=&limit=` | Export audit |
| POST | `/v1/admin/audit/prune?days=` | Retensi data |
| GET | `/v1/admin/policies` | Matriks RBAC + konfigurasi |
| GET | `/v1/admin/stats` | Statistik audit per domain |

### 7.8 Internal mcp-hub

`POST /internal/ephemeral-auth`, `POST /internal/ephemeral-login`, `DELETE /internal/ephemeral-auth/{ref}`, `POST /internal/embed`. Semua fail-closed dengan `MCP_AUTH_TOKEN`.

## 8. Runtime Agent

### 8.1 Alur run

1. Auth + rate limit RPM.
2. Approval (mode offensive) & resolusi server MCP eksternal (`mcp_servers`).
3. Domain routing (LLM bila `domain` kosong) + RBAC domain/mode.
4. Guardrail kredensial mentah (Auth Guard).
5. **Atomic budget reservation** (Redis INCRBY, dicap ke sisa budget).
6. Planner: bila `should_decompose` (mode `deep`, tugas panjang, daftar bernomor) → LLM planner → fallback heuristik, max `MAX_PLAN_STEPS`.
7. Semantic cache (advisory, non-tool, non-auth): hit → balas tanpa LLM.
8. Eksekusi:
   - Satu langkah → single-shot agent (timeout `AGENT_RUN_TIMEOUT`).
   - Multi-langkah → worker per langkah, retry 1x pada error upstream, self-check kualitas + retry korektif.
9. Settle budget, log usage event (`router`/`planner`/`worker`/`compat`), audit (`tool_calls`, `cost_usd`, `run_id`), simpan turn, update state run, revoke Auth Guard.

### 8.2 Token optimization

- **Intelligent router** memilih tier `offensive/code/worker/fast` dari domain+mode+kompleksitas.
- **Context compression** (`CONTEXT_MAX_CHARS`) & **history pruning** berbasis budget karakter.
- **Semantic cache**: scope `owner_id+domain+mode`, cosine distance < threshold, TTL.
- **Tool output compression** di mcp-hub (ANSI/kontrol dibuang, duplikat & blank dirapikan, head+tail cap).
- **Cost tracking**: `MODEL_PRICING_JSON` + `attempt`/`fallback_used`.

### 8.3 Persistent memory

`POST /v1/memory` menyimpan catatan `{domain,key,content}`; blok `<memory>` otomatis disuntikkan ke konteks run (single & multi-langkah), dibatasi `MEMORY_MAX_CHARS`.

## 9. MCP Hybrid

- **Builtin**: 8 mount mcp-hub (infra, devsecops, database, database-meta, code, office, devsecops-sandbox, database-sandbox) otomatis di-seed di registry.
- **Remote**: `transport: "http"` + `endpoint` URL StreamableHTTP; header kredensial opsional (dienkripsi).
- **Local**: `transport: "stdio"` + `endpoint` = command, `args`, `env`.
- **Permission**: `allowed_roles` (kosong = semua role) + `allowed_tools` (kosong = semua tool); admin mengelola.
- **Credentials**: disimpan terenkripsi; API hanya mengembalikan `header_names`/`env_names`.
- **Lifecycle**: `enable`/`disable`, `last_status`, `last_checked_at`.
- **Discovery**: `list_tools` per server/agregat; hasil difilter role & allowlist.
- **Observability**: `mcp_tool_events` mencatat discovery (gateway) dan `tools/call` (mcp-hub: actor, server, tool, status, durasi).

Contoh menambah remote MCP:

```bash
curl -s -X POST http://127.0.0.1:8000/v1/mcp/servers \
  -H "X-API-Key: $GATEWAY_API_KEY" -H 'Content-Type: application/json' \
  -d '{"server_id":"ext-1","name":"External","transport":"http",
       "endpoint":"https://mcp.example.com/mcp",
       "headers":{"Authorization":"Bearer <token>"},
       "allowed_roles":["admin"],"allowed_tools":[]}'
```

Lampirkan ke run: `"mcp_servers":["ext-1"]` pada body `/v1/agent/run`.

## 10. Ekstensi VS Code

Lokasi: `vscode-extension/`. Build & install:

```bash
cd vscode-extension
npm install && npm run typecheck && npm run compile
npx vsce package --no-dependencies      # -> agentworkbench-vscode-0.2.0.vsix
code --install-extension ./agentworkbench-vscode-0.2.0.vsix
```

Login: Activity Bar → AgentWorkbench → **Login** (Gateway URL `http://127.0.0.1:8000`, API key). Key disimpan di SecretStorage.

Fitur:
- Sidebar chat streaming, model selector, usage footer, Stop, New Chat.
- **Local coding**: workspace context (folder/file/selection/diagnostik), file reader, code search, diagnostics viewer, apply response dengan **diff review**, terminal executor (allowlist, no-shell, timeout, approval), test runner (npm/go/cargo/pytest).
- Settings: `baseUrl`, `defaultModel`, `maxTokens`, `stream`, `usageWindowHours`, `includeWorkspaceContext`, `contextMaxChars`, `commandTimeoutSec`, `allowedCommands`, `approvals.terminal|tests|fileEdit` (`ask/allow/deny`).

Keamanan lokal: `spawn(shell:false)`, metacharacter ditolak, environment disanitasi, approval default `ask`.

## 11. Observability, Evaluation & Governance

- **Metrics**: `GET /v1/metrics` (Prometheus) — import ke Grafana/Prometheus.
- **Overview**: `GET /v1/admin/overview?hours=24`.
- **Audit export**: JSON/CSV; **retensi**: `POST /v1/admin/audit/prune?days=30`.
- **Policies**: `GET /v1/admin/policies`.
- **Eval golden-set**:

```bash
cd gateway
python eval.py --base-url http://127.0.0.1:8000 --key "$GATEWAY_API_KEY"
python eval.py --cases my_cases.json
```

Format case: `{"name","prompt","expect":["substring"],"model","max_tokens"}`. Exit code 0 bila semua lulus.

## 12. Operasi

### 12.1 Health & readiness

```bash
docker compose ps                       # gateway/mcp-hub/postgres healthy
curl -s http://127.0.0.1:8000/health    # versi 2.16.0
curl -s http://127.0.0.1:8000/ready     # ready:true
```

Compose healthcheck: gateway `/health`, mcp-hub `/health` (Bearer `MCP_AUTH_TOKEN`); gateway menunggu mcp-hub `service_healthy`.

### 12.2 Backup & restore

```bash
./scripts/backup.sh                     # -> backups/agent_platform-<stamp>.sql.gz
INCLUDE_WORKSPACE=1 ./scripts/backup.sh # + workspace tar.gz
./scripts/restore.sh backups/agent_platform-<stamp>.sql.gz
```

### 12.3 Release

```bash
./scripts/build-release.sh   # syntax check + VSIX + docker build
```

### 12.4 CI

`.github/workflows/ci.yml`:
- backend: `requirements-test.txt`, `py_compile`, unittest gateway + mcp-hub.
- extension: `npm ci`, `typecheck`, `compile`.

### 12.5 Rotasi rahasia

- Rotasi API key user: `POST /v1/keys/{id}/rotate` (atau admin rotate user).
- Rotasi `MCP_AUTH_TOKEN`: ubah `.env`, lalu `docker compose up -d --force-recreate agent-gateway mcp-hub`.
- Vault/MCP credential key: mengganti `VAULT_ENCRYPTION_KEY`/`MCP_CREDENTIALS_KEY` membuat ciphertext lama tidak terbaca — buat ulang kredensial terkait.

## 13. Keamanan (ringkas)

- **Auth Guard**: kredensial target disimpan ephemeral (TTL, origin-pinned, anti-SSRF, auto-revoke), tidak pernah ke LLM; handle `auth_ref` terikat actor.
- **SSRF**: blok loopback/privat/DNS non-publik, userinfo URL, port layanan internal; validasi tiap redirect.
- **MCP fail-closed**: tanpa `MCP_AUTH_TOKEN`, mcp-hub menolak semua request (503).
- **Tool permission**: matriks role×tool di mcp-hub + `allowed_roles`/`allowed_tools` registry; live MCP admin-only.
- **Eksekusi lokal (VS Code)**: allowlist, no-shell, timeout, env sanitized, approval modal.
- **Rahasia**: `.env` gitignored; password API key di-hash SHA-256; kredensial MCP/vault dienkripsi Fernet; respons API memask nilai sensitif.
- **Approval**: mode offensive wajib approval; audit mencatat keputusan.

## 14. Troubleshooting

| Gejala | Penyebab umum | Solusi |
| --- | --- | --- |
| `All models failed` / 502 | API key/kuota/URL provider | `check_llm.py`, cek `/health` providers, cek `.env` |
| `/ready` 503 | DB/Redis/mcp-hub/provider down | `docker compose ps`, cek log service |
| 401 di semua endpoint | Key salah/kosong | Gunakan `GATEWAY_API_KEY` atau key `/v1/keys`; header Bearer/X-API-Key |
| 403 offensive | Approval belum approved | `POST /v1/approvals` → approve → kirim `approval_id` |
| 429 | RPM/budget habis | Tunggu reset (00:00 WIB) atau naikkan limit role |
| Cache tidak hit | Tool/auth/offensive, threshold ketat | Cek `SEMANTIC_CACHE_*`; cache hanya advisory non-tool |
| MCP discovery error | Endpoint/token/role | `POST .../test`, cek `last_status`, `GET /v1/mcp/events` |
| Ekstensi login gagal | Gateway tidak reachable dari remote | Install VSIX di Remote, cek `/ready`, port-forward |
| Terminal extension ditolak | Binary tak ada di allowlist / metachar | Ubah `agentworkbench.allowedCommands`; tanpa `; | &` |
| Test runner tak terdeteksi | Tidak ada marker | Tambah `package.json scripts.test`, `go.mod`, `Cargo.toml`, `pytest.ini`, `pyproject.toml` |
| Database penuh | Audit/usage menumpuk | `POST /v1/admin/audit/prune?days=30` |

## 15. Riwayat Fase

1. **Security & Isolation** — auth guard ownership, session isolation, MCP fail-closed, SSRF, tenant isolation, encrypted vault, exec policy.
2. **Reliability & Usage Accounting** — atomic budget, LLM usage events, RAG observability, `/ready`, lifecycle, tool tracking & cancellation.
3. **Token Optimization** — intelligent router, context compression/pruning, semantic cache (tenant), tool output compression, benchmark, cost tracking.
4. **Agent Runtime Evolution** — lifecycle runs, persistent memory, planner/decomposition, bounded multi-agent, tool permissions, quality recovery.
5. **VS Code API Foundation** — models/chat/responses/SSE, agent runs, approvals/cancel, usage, API key lifecycle.
6. **Native VS Code Extension MVP** — scaffold, auth, sidebar chat, model selector, streaming, usage, VSIX packaging.
7. **Local Coding Execution** — workspace context, reader/search, diagnostics, diff-reviewed edit, terminal, tests, approvals.
8. **MCP Hybrid Integration** — registry, remote/local connectors, lifecycle, discovery, permissions, credentials, tool observability.
9. **Observability, Evaluation & Governance** — metrics, overview, audit export/prune, policies, golden-set eval.
10. **Production Hardening & Deployment** — CI, healthcheck, backup/restore, release script, version alignment 2.16.0.
11. **Billing & Marketplace Release** — billing plan/kuota/ledger, dashboard biaya, BYOK terenkripsi, hybrid usage, VSIX privat + publikasi marketplace, kebijakan kompatibilitas.
12. **Advanced Workbench** — workflow DAG builder + UI, benchmark lab, project indexing semantik, context retrieval, background tasks, cost analytics lanjutan.

## 16. Testing

```bash
# gateway (92 test)
cd gateway && python -m unittest discover -s tests -p "test_*.py" -v

# mcp-hub (19 test)
cd ../mcp_servers && python -m unittest discover -s tests -p "test_*.py" -v

# extension
cd ../vscode-extension && npm run typecheck && npm run compile

# eval golden-set (butuh gateway + key)
cd ../gateway && python eval.py
```

Cakupan: auth vault/SSRF/exec policy, budget atomic, router/kompresi/cache eligibility, planner/quality, MCP registry/secrets/permission, compat payloads, observability, billing (quota/plan/BYOK match), workbench (topo sort/scoring/chunking), extension pure logic (command safety, test detection, context builder, versi).

## 17. Checklist Pemeliharaan

- [ ] `/ready` 200 dan semua container healthy.
- [ ] Rotasi API key & `MCP_AUTH_TOKEN` sesuai kebijakan.
- [ ] Backup harian (`scripts/backup.sh`) + uji restore berkala.
- [ ] Audit prune sesuai retensi (`/v1/admin/audit/prune`).
- [ ] Pantau `/v1/metrics` (token, cost, error, cache hit).
- [ ] Jalankan `eval.py` setelah mengganti model/chain.
- [ ] `npm run typecheck` ekstensi sebelum rilis VSIX.
- [ ] Review `GET /v1/admin/policies` saat mengubah RBAC/limit.

## 18. Billing & Marketplace

**Plan default**: admin `unlimited`, role lain `free`. Plan tersedia: `free`, `pro`, `team`, `unlimited` (kuota `0` = tak terbatas). Kuota dihitung dari `llm_usage_events` bulan berjalan dengan `billing_mode='platform'`; BYOK tidak membebani kuota.

Alur admin:
```bash
curl -X POST :8000/v1/billing/plan -H "x-api-key: $KEY" -H 'content-type: application/json' \
  -d '{"owner_id":"user1","plan":"pro"}'
curl -X POST :8000/v1/billing/topup -H "x-api-key: $KEY" -H 'content-type: application/json' \
  -d '{"owner_id":"user1","amount_usd":25,"note":"kredit Q1"}'
curl ':8000/v1/billing/dashboard?days=30' -H "x-api-key: $KEY"
```
BYOK:
```bash
curl -X POST :8000/v1/byok -H "x-api-key: $KEY" -H 'content-type: application/json' \
  -d '{"provider":"openai","kind":"openai","api_key":"sk-...","model_prefix":"gpt-"}'
```
Key dienkripsi dengan kunci Fernet yang sama seperti kredensial MCP; rotasi `MCP_CREDENTIALS_KEY` memerlukan input ulang BYOK.

Rilis:
```bash
./scripts/package-vsix.sh        # artifacts/*.vsix + .sha256
VSCE_PAT=... ./scripts/publish-marketplace.sh
```
Lihat `vscode-extension/MARKETPLACE.md` untuk checklist dan kebijakan kompatibilitas.

## 19. Advanced Workbench

**Workflow** adalah DAG step: `{id, prompt, depends_on[], domain, max_tokens}`. Validasi menolak id duplikat, dependency hilang, dan siklus. Eksekusi berurutan (topologis) memakai model `fast` secara default; hasil step sebelumnya disuntikkan (maks 3000 karakter) ke step berikutnya.

```bash
curl -X POST :8000/v1/workflows -H "x-api-key: $KEY" -H 'content-type: application/json' -d '{
  "name":"Coding Pipeline",
  "steps":[
    {"id":"planner","prompt":"Rencanakan fitur X"},
    {"id":"coder","depends_on":["planner"],"prompt":"Implementasikan rencana"},
    {"id":"reviewer","depends_on":["coder"],"prompt":"Review keamanan & bug"}
  ]}'
curl -X POST :8000/v1/workflows/<id>/run -H "x-api-key: $KEY" -H 'content-type: application/json' -d '{"model":"fast"}'
```

**Benchmark Lab**: `POST /v1/benchmarks` dengan `cases:[{prompt, expect:[...], model?, name?}]`, lalu `POST /v1/benchmarks/{id}/run`. Skor = rasio kasus yang memuat semua `expect` (case-insensitive).

**Project index**: kirim `{files:[{path,content}]}` ke `POST /v1/project/index` (maks 200 file, 20 chunk/file; embedding via mcp-hub). Cari dengan `GET /v1/project/search?q=...` atau ambil blok prompt dengan `GET /v1/project/context?q=...`. Tabel `project_index` memakai pgvector; belum ada ANN index (cocok untuk repo kecil/menengah).

**Background tasks**: `POST /v1/tasks {"kind":"workflow|benchmark|index","payload":{...}}`. Worker in-process (start saat lifespan) mengklaim task `queued` dengan `FOR UPDATE SKIP LOCKED`. Task yang berstatus `running` saat proses restart perlu dijalankan ulang (belum ada recovery otomatis).

**UI**: buka `http://127.0.0.1:8000/workbench`, isi API key, lalu gunakan panel workflow/benchmark/billing/tasks.

---

Dokumen ini mencakup Phase 0–10. Untuk detail API interaktif, buka `http://127.0.0.1:8000/docs`.
