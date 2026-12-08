# agent-platform

Platform orkestrasi AI multi-domain untuk rekayasa perangkat lunak, DevSecOps, dan audit keamanan aplikasi web terautentikasi (*Authorized Web QA Security Auditing*). Dirancang dengan arsitektur isolasi kredensial *zero-leak*, eksekusi tool berbasis Model Context Protocol (MCP), serta aturan kalibrasi pelaporan berbasis bukti aktual.

---

## Arsitektur Sistem

Platform terdiri dari tiga komponen utama yang diorkestrasi melalui Docker Compose:

```text
+-----------------------------------------------------------------------------+
| Web UI (React + TypeScript + Vite + Tailwind CSS)                           |
| - Domain Workspace  : Auto, Code Engineering, DevSecOps                     |
| - Execution Mode    : auto, fast, deep, offensive                           |
| - + Auth Guard      : 3-Column Login Exchange & Header/Cookie Vault         |
+--------------------------------------+--------------------------------------+
                                       | HTTP / SSE (/v1/chat, /v1/chat/stream)
                                       v
+-----------------------------------------------------------------------------+
| agent-gateway (FastAPI / Python 3.12)                                       |
| - Multi-Domain Prompt Router & Offensive QA Calibration Guardrails          |
| - Ephemeral Auth Metadata Injector (<ephemeral_auth> tanpa rahasia mentah)  |
| - Post-Turn Automatic Credential Revocation                                 |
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
Fitur Utama
1. Multi-Domain & Execution Modes
Domain Workspace: Pemisahan konteks operasional untuk Auto, Code Engineering, dan DevSecOps.

Mode Non-Offensive (auto, fast, deep): Inspeksi kode, pembuatan patch hemat token, validasi DDL database, audit repositori GitHub, dan pemeriksaan target web tunggal.

Mode Offensive QA (offensive): Rangkaian audit keamanan web menyeluruh (full-chain) untuk target QA berwenang yang mencakup pemetaan permukaan serang, inspeksi bundle JavaScript, AuthZ differential (terautentikasi vs anonim), pengujian CORS/header/refleksi, dan pemindaian Nuclei terarah.

2. Ephemeral Auth Guard (Zero-Leak Credential Vault)
Isolasi Kredensial Penuh: Password, cookie sesi, dan token Bearer disimpan sementara di memori mcp-hub dan tidak pernah diteruskan ke konteks LLM, riwayat percakapan, atau teks laporan. Model hanya menerima handle referensi sementara (auth_ref), origin yang dikunci (allowed_origin), dan ringkasan metadata audit cookie.

Login Exchange 3 Kolom: Pertukaran kredensial langsung ke endpoint login target melalui /internal/ephemeral-login dengan pilihan identifier (email atau username) dan password. Mendukung penangkapan cookie (Set-Cookie) maupun token JSON (access_token, accessToken, token, jwt, id_token).

Header / Cookie Vault: Mendukung target dengan alur SSO, OAuth, MFA, atau Captcha melalui injeksi manual header Cookie atau Authorization.

Proteksi Anti-SSRF & Auto-Revoke: Memblokir alamat loopback (localhost, 127.0.0.0/8), domain internal (.local, .internal), dan jaringan privat (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16). Seluruh handle kredensial dicabut otomatis segera setelah satu siklus audit selesai atau saat TTL berakhir.

3. Audit Siklus Hidup & Flag Set-Cookie
Mengevaluasi header Set-Cookie langsung dari respons POST login tanpa membocorkan nilai cookie ke model.

Membedakan cookie aktif (action=SET) dengan cookie yang dihapus server (action=CLEARED via nilai kosong, Max-Age<=0, atau Expires 1970).

Memeriksa keberadaan flag keamanan (HttpOnly, Secure, SameSite) beserta atribut Path, Domain, Max-Age, dan Expires.

4. Guardrail Non-Destruktif & Kalibrasi Laporan
Safe Method Lock: probe_web_endpoint membatasi metode HTTP pada GET, HEAD, dan OPTIONS untuk mencegah mutasi data produksi/staging secara tidak sengaja.

Anti-Severity Inflation: Endpoint mutasi (POST, PUT, DELETE) yang hanya merespons 405 Method Not Allowed saat diuji GET dipisahkan ke bagian Coverage Gap / Perlu Uji Manual dan dilarang dinaikkan menjadi temuan terverifikasi CRITICAL, HIGH, atau MEDIUM.

Anti-Spekulasi: Klaim framework atau runtime backend dilarang tanpa header atau fingerprint eksplisit.

Skenario Manual Bersih: Rekomendasi uji manual lanjutan (curl) menggunakan variabel lingkungan lokal operator tanpa mencantumkan handle cred_* yang sudah kedaluwarsa.

Struktur Direktori

agent-platform/
├── docker-compose.yml          # Orkestrasi agent-gateway, mcp-hub, dan volume fastembed_cache
├── .env.example                # Template konfigurasi environment
├── README.md                   # Dokumentasi platform dan changelog
├── gateway/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── main.py                 # FastAPI gateway, SSE stream, prompt router, aturan kalibrasi
├── mcp_servers/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── server.py               # FastMCP server & internal vault endpoints
│   ├── auth_vault.py           # Ephemeral vault, Login Exchange, Set-Cookie lifecycle auditor
│   ├── web_scanner.py          # Web target auditor, AuthZ differential probe, Nuclei wrapper
│   ├── devsecops.py            # Full repo audit, Gitleaks, Trivy, SAST patterns
│   └── db_policy.py            # Validasi kebijakan SQL DDL
└── web/
    ├── package.json
    ├── tsconfig.json
    ├── vite.config.ts
    └── src/
        └── App.tsx             # Antarmuka SPA React + TypeScript + Tailwind CSS

Konfigurasi Environment (.env)Siapkan file .env pada root direktori sebelum menjalankan container:VariabelWajibDeskripsiLLM_API_KEYYaAPI key untuk provider model LLMLLM_BASE_URLYaBase URL endpoint kompatibel OpenAIMCP_AUTH_TOKENYaToken rahasia komunikasi internal agent-gateway ke mcp-hubDATABASE_URLOpsionalKoneksi PostgreSQL untuk penyimpanan sesi/metadataDATABASE_RO_URLOpsionalKoneksi read-only untuk inspeksi skema database

Instalasi & Menjalankan Layanan
Prasyarat
Docker dan Docker Compose v2

Node.js 22+ (untuk build SPA secara lokal; dapat digantikan container node:22-alpine)

Build dan Start
# 1. Build frontend SPA
cd web
npm install
npm run build
cd ..

# 2. Build dan jalankan layanan backend + MCP Hub
docker compose up -d --build

# 3. Verifikasi status layanan
docker compose ps

akses http://localhost:8000

Daftar Endpoint & MCP Tools
Internal Vault Endpoints (mcp-hub)
POST /internal/ephemeral-auth — Menyimpan header Cookie atau Authorization terikat origin ke vault sementara.

POST /internal/ephemeral-login — Menjalankan pertukaran login ke target, mengaudit header Set-Cookie, dan mengembalikan auth_ref + cookie_audit.

DELETE /internal/ephemeral-auth/{auth_ref} — Mencabut handle kredensial sebelum TTL berakhir.

MCP Tools
audit_web_target — Analisis menyeluruh target web: TLS, CSP, security headers, sensitive paths, inspeksi chunk JS, dan cookie.

probe_web_endpoint — Uji aktif non-destruktif (methods, cors, reflection, headers, authz differential Auth vs Anon).

run_nuclei_scan — Pemindaian template Nuclei terarah berdasarkan profil target (api, quick, dll.).

audit_github_repo / run_full_audit — Pemindaian rahasia (Gitleaks), kerentanan dependensi (Trivy), dan pola SAST.

validate_ddl_proposal — Validasi keamanan dan kepatuhan skema DDL SQL.

Panduan Operasional: Audit Keamanan Terautentikasi
Buka http://localhost:8000, buat sesi baru, pilih domain DevSecOps, dan atur mode eksekusi ke offensive.

Buka panel + Auth Guard:

Tab Login Exchange: Masukkan URL endpoint login target (contoh: https://target-qa.example/api/auth/login), pilih jenis identifier (email atau username), masukkan kredensial akun uji QA, lalu simpan hingga status berubah menjadi Auth Guard: ON.

Tab Header / Cookie: Gunakan tab ini apabila target menggunakan SSO, OAuth, atau memerlukan injeksi cookie/Bearer manual.

Kirim prompt audit yang mencakup ruang lingkup evaluasi:

Plaintext
Lakukan authenticated security audit pada https://<DOMAIN_TARGET>/ dengan fokus:
1. Evaluasi flag keamanan cookie sesi dari metadata login_set_cookie_audit pada blok ephemeral_auth.
2. Uji AuthZ differential (Auth vs Anon) pada endpoint identitas (mis. /api/auth/me).
3. Uji IDOR/BOLA read-only (GET) dengan membandingkan resource milik akun uji terhadap ID akun lain.
4. Masukkan endpoint mutasi (POST/PUT/DELETE) yang hanya merespons 405 ke bagian Coverage Gap, jangan dinaikkan menjadi temuan terverifikasi.
Tindak lanjuti daftar Coverage Gap (endpoint mutasi seperti POST, PUT, DELETE, rate limiting, dan session revocation) menggunakan pengujian manual terisolasi di luar guard read-only.

Riwayat Pengembangan (Changelog)
v2.8 — Login Exchange, Cookie Lifecycle Audit & Calibration Hardening
Menambahkan endpoint internal /internal/ephemeral-login dan form Login Exchange 3 kolom (URL Login, pemilih email/username, Password) di Web UI.

Mengimplementasikan _audit_login_set_cookies di mcp_servers/auth_vault.py untuk mengaudit flag HttpOnly, Secure, SameSite, atribut Path/Domain/Max-Age/Expires, serta membedakan aksi action=SET vs action=CLEARED (Max-Age=0 / nilai kosong).

Meneruskan metadata login_set_cookie_audit ke jalur non-streaming maupun streaming (/v1/chat/stream) di gateway/main.py.

Memperketat aturan kalibrasi pada OFFENSIVE_MODE_ADDENDUM untuk mencegah inflasi severity pada endpoint 405, menghapus tebakan stack backend tanpa bukti, dan melarang kemunculan handle cred_* pada skenario curl.

Menambahkan volume persisten fastembed_cache di docker-compose.yml untuk mempercepat startup mcp-hub.

Membersihkan tampilan empty-state Web UI di seluruh domain (Auto, Code Engineering, DevSecOps).

v2.7 — Ephemeral Auth Guard & Zero-Leak Vault
Membangun mcp_servers/auth_vault.py dengan penyimpanan kredensial sementara berbasis TTL (auth_ref), penguncian origin (allowed_origin), proteksi anti-SSRF, dan pencabutan otomatis pasca-eksekusi.

Menambahkan drawer + Auth Guard di Web UI untuk injeksi Header / Cookie terisolasi.

v2.5 — Active Web QA & Offensive Mode
Menambahkan modul mcp_servers/web_scanner.py (audit_web_target, probe_web_endpoint, run_nuclei_scan).

Mengimplementasikan pengujian AuthZ differential (Auth vs Anon), analisis CSP/CORS/security headers, inspeksi chunk JS, serta kunci metode non-destruktif (GET, HEAD, OPTIONS).

v2.0 — MCP Hub & Local Semantic Tooling
Memisahkan eksekusi tool ke container agent-mcp-hub berbasis FastMCP dengan autentikasi token bearer internal.

Menambahkan pemindai DevSecOps (Gitleaks, Trivy, SAST), validator DDL database (db_policy.py), dan routing tool lokal berbasis FastEmbed.

v1.0 — Core Gateway & Multi-Domain Workspace
Inisialisasi agent-gateway berbasis FastAPI dengan dukungan Server-Sent Events (SSE) streaming.

Membangun antarmuka pengguna gelap berbasis React, TypeScript, dan Tailwind CSS dengan manajemen sesi dan pemilih domain (Auto, Code Engineering, DevSecOps).

Catatan Penggunaan & Kepatuhan
Seluruh fitur Active Web QA dan Offensive Mode pada platform ini ditujukan secara eksklusif untuk pengujian keamanan yang memiliki izin tertulis pada sistem milik sendiri atau lingkungan QA yang berwenang.
