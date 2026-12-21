import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import time
import urllib.parse
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Optional

import asyncpg
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from mcp.server.fastmcp import FastMCP
import inspect
try:
    from mcp.server.transport_security import TransportSecuritySettings
except ImportError:
    TransportSecuritySettings = None


def _make_mcp(name: str) -> FastMCP:
    if TransportSecuritySettings is not None and "transport_security" in inspect.signature(FastMCP.__init__).parameters:
        extra_hosts = [
            h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()
        ]
        extra_origins = [
            o.strip() for o in os.getenv("MCP_ALLOWED_ORIGINS", "").split(",") if o.strip()
        ]
        return FastMCP(
            name,
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=[
                    "127.0.0.1:*", "localhost:*", "mcp-hub:*", "mcp-hub",
                    "agent-mcp-hub:*", "agent-mcp-hub", *extra_hosts,
                ],
                allowed_origins=[
                    "http://127.0.0.1:*", "http://localhost:*", "http://mcp-hub:*", *extra_origins,
                ],
            ),
        )
    return FastMCP(name)
try:
    from fastembed import TextEmbedding
except ImportError:
    TextEmbedding = None  # type: ignore[assignment,misc]

from db_policy import validate_ddl_proposal
from devsecops import run_full_audit, run_gitleaks, run_sast_patterns, run_trivy
from auth_vault import exchange_login_to_vault, revoke_ephemeral_auth, store_ephemeral_auth
from web_scanner import audit_web_target_async, probe_web_endpoint_async, run_nuclei_scan_async
from tool_output import compress_tool_output
from tool_permissions import tool_allowed, deny_message

MCP_AUTH_TOKEN = os.getenv("MCP_AUTH_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DATABASE_RO_URL = os.getenv("DATABASE_RO_URL", "").strip()
WORKSPACE_ROOT = Path(os.getenv("WORKSPACE_ROOT", "/workspace"))
EMBEDDING_MODEL_NAME = os.getenv("EMBEDDING_MODEL", "intfloat/multilingual-e5-small")

# Identitas pengguna (actor) yang melakukan permintaan MCP; diisi oleh middleware
# dari header X-Actor-Id yang dikirim agent-gateway untuk binding kepemilikan.
_ACTOR_CTX: ContextVar[str] = ContextVar("mcp_actor", default="")
# Role pemanggil (dari header X-Role yang dikirim gateway) untuk tool permission enforcement.
_ROLE_CTX: ContextVar[str] = ContextVar("mcp_role", default="")

rag_pool: Optional[asyncpg.Pool] = None
ro_pool: Optional[asyncpg.Pool] = None
embedder: Optional[object] = None
rag_db_ready = False
db_ro_ready = False


def _format_dsn(raw: str) -> str:
    if not raw:
        return raw
    return raw.replace("postgresql+asyncpg://", "postgresql://")


async def _init_pools_and_model() -> None:
    global rag_pool, ro_pool, embedder, rag_db_ready, db_ro_ready
    enable_embed = os.getenv("ENABLE_FASTEMBED", "").strip().lower()
    should_load_embed = (
        TextEmbedding is not None
        and enable_embed != "false"
        and (bool(DATABASE_URL) or enable_embed == "true")
    )
    if should_load_embed:
        try:
            def _load_embedder():
                for name in (EMBEDDING_MODEL_NAME, "intfloat/multilingual-e5-small", "BAAI/bge-small-en-v1.5"):
                    try:
                        return TextEmbedding(model_name=name)
                    except Exception:
                        continue
                return TextEmbedding()
            embedder = await asyncio.to_thread(_load_embedder)
        except Exception as e:
            print(f"Gagal memuat embedding model: {e}")

    if DATABASE_URL:
        try:
            rag_pool = await asyncpg.create_pool(dsn=_format_dsn(DATABASE_URL), min_size=1, max_size=4)
            async with rag_pool.acquire() as conn:
                await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS knowledge_documents (
                        id BIGSERIAL PRIMARY KEY,
                        owner_id TEXT NOT NULL DEFAULT 'global',
                        source TEXT NOT NULL,
                        title TEXT NOT NULL,
                        category TEXT NOT NULL DEFAULT 'general',
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS knowledge_chunks (
                        id BIGSERIAL PRIMARY KEY,
                        document_id BIGINT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
                        chunk_index INT NOT NULL,
                        content TEXT NOT NULL,
                        embedding vector(384)
                    )
                    """
                )
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS mcp_tool_events (
                        id BIGSERIAL PRIMARY KEY,
                        actor_id TEXT,
                        server_id TEXT,
                        server_name TEXT,
                        tool_name TEXT,
                        status TEXT NOT NULL,
                        duration_ms INT NOT NULL DEFAULT 0,
                        error TEXT,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
            rag_db_ready = True
        except Exception as e:
            rag_db_ready = False
            print(f"Gagal inisialisasi RAG PostgreSQL: {e}")

    if DATABASE_RO_URL:
        try:
            ro_pool = await asyncpg.create_pool(dsn=_format_dsn(DATABASE_RO_URL), min_size=1, max_size=3)
            async with ro_pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            db_ro_ready = True
        except Exception:
            db_ro_ready = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    await _init_pools_and_model()
    async with AsyncExitStack() as stack:
        for mcp_srv in MCP_SERVERS:
            await stack.enter_async_context(mcp_srv.session_manager.run())
        try:
            yield
        finally:
            if rag_pool:
                await rag_pool.close()
            if ro_pool:
                await ro_pool.close()


app = FastAPI(title="Agent MCP Hub", lifespan=lifespan)


async def _log_tool_event(
    actor_id: str | None,
    server_name: str | None,
    tool_name: str,
    status: str,
    duration_ms: int,
) -> None:
    """Observability best-effort: catat pemanggilan tool MCP ke PostgreSQL."""
    pool = rag_pool or ro_pool
    if not pool:
        return
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO mcp_tool_events (actor_id, server_name, tool_name, status, duration_ms)
                VALUES ($1,$2,$3,$4,$5)
                """,
                actor_id, server_name, tool_name, status, int(duration_ms),
            )
    except Exception:
        pass


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    # Public minimal readiness probe for PaaS healthchecks (no sensitive info).
    if request.method == "GET" and request.url.path in ("/", "/healthz"):
        return JSONResponse({"status": "ok", "service": "agent-mcp-hub"})
    # Fail-closed: bila token internal belum dikonfigurasi, tolak seluruh akses.
    if not MCP_AUTH_TOKEN:
        return JSONResponse(
            {"detail": "MCP hub auth token belum dikonfigurasi (fail-closed)."},
            status_code=503,
        )
    auth = request.headers.get("authorization", "")
    expected = f"Bearer {MCP_AUTH_TOKEN}"
    if not secrets.compare_digest(auth, expected):
        return JSONResponse({"detail": "Unauthorized MCP hub token"}, status_code=401)
    actor = (request.headers.get("x-actor-id") or "").strip().lower()
    role = (request.headers.get("x-role") or "").strip().lower()
    token = _ACTOR_CTX.set(actor)
    role_token = _ROLE_CTX.set(role)

    started = time.perf_counter()
    tool_name: str | None = None
    server_name: str | None = None
    if request.method == "POST" and request.url.path.rstrip("/").endswith("/mcp"):
        try:
            raw = await request.body()
            payload = json.loads(raw) if raw else None
            messages = payload if isinstance(payload, list) else [payload]
            for msg in messages:
                if isinstance(msg, dict) and msg.get("method") == "tools/call":
                    params = msg.get("params") or {}
                    tool_name = str(params.get("name") or "") or None
                    break
            path = request.url.path.strip("/")
            server_name = path.split("/")[0] if path else None
        except Exception:
            pass

    response = None
    try:
        response = await call_next(request)
        return response
    finally:
        if tool_name:
            duration = int((time.perf_counter() - started) * 1000)
            ok = response is not None and getattr(response, "status_code", 500) < 400
            await _log_tool_event(actor or None, server_name, tool_name, "ok" if ok else "error", duration)
        _ROLE_CTX.reset(role_token)
        _ACTOR_CTX.reset(token)


def _enforce_tool(tool_name: str) -> str | None:
    """Kembalikan pesan penolakan bila role pemanggil tidak diizinkan memakai tool."""
    role = _ROLE_CTX.get() or "viewer"
    if not tool_allowed(role, tool_name):
        return deny_message(tool_name, role)
    return None


@app.get("/health")
async def health():
    dim = getattr(embedder, 'embedding_size', 384) if embedder else 384
    return {
        "status": "ok",
        "rag_db_ready": rag_db_ready,
        "db_ro_ready": db_ro_ready,
        "embedding_model": EMBEDDING_MODEL_NAME,
        "embedding_dim": dim,
    }


@app.post("/internal/embed")
async def internal_embed(request: Request):
    body = await request.json()
    texts = body.get("texts") or []
    if not texts or not embedder:
        return {"vectors": []}
    vecs = await asyncio.to_thread(lambda: [v.tolist() for v in embedder.embed(texts)])
    return {"vectors": vecs}


# --- Host-Bound MCP Servers ---
infra_mcp = _make_mcp("infra-mcp")
devsecops_mcp = _make_mcp("devsecops-mcp")
database_mcp = _make_mcp("database-mcp")
database_meta_mcp = _make_mcp("database-meta-mcp")
code_mcp = _make_mcp("code-mcp")
office_mcp = _make_mcp("office-mcp")


def _docker_api_base() -> str:
    raw = os.getenv("DOCKER_HOST", "tcp://docker-proxy:2375").strip()
    return raw.replace("tcp://", "http://").rstrip("/")


@infra_mcp.tool()
async def list_containers(all_containers: bool = True) -> str:
    """Daftar container Docker pada host melalui docker-proxy."""
    denied = _enforce_tool("list_containers")
    if denied:
        return denied
    url = f"{_docker_api_base()}/containers/json?all={'1' if all_containers else '0'}"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            items = resp.json()
        lines = []
        for c in items:
            cid = str(c.get("Id", ""))[:12]
            name = (c.get("Names") or [""])[0].lstrip("/")
            lines.append(f"{cid}\t{name}\t{c.get('Image', '')}\t{c.get('Status', '')}")
        return "\n".join(lines) or "Tidak ada container."
    except Exception as e:
        return f"Gagal query docker-proxy: {e}"


@infra_mcp.tool()
async def get_container_logs(container_name: str, tail: int = 80) -> str:
    """Ambil tail log container tertentu secara aman."""
    denied = _enforce_tool("get_container_logs")
    if denied:
        return denied
    safe_tail = max(10, min(tail, 200))
    safe_name = urllib.parse.quote(container_name.strip(), safe="")
    url = f"{_docker_api_base()}/containers/{safe_name}/logs?stdout=1&stderr=1&tail={safe_tail}"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            cleaned = re.sub(r"[\x00-\x08\x0b-\x1f]", "", resp.text)
        return cleaned.strip()[:4000] or "(log kosong)"
    except Exception as e:
        return f"Gagal mengambil log `{container_name}`: {e}"


@devsecops_mcp.tool()
async def run_security_audit(subpath: str = ".") -> str:
    """Jalankan audit keamanan gabungan (Gitleaks + Trivy + SAST) pada /workspace."""
    denied = _enforce_tool("run_security_audit")
    if denied:
        return denied
    return compress_tool_output(
        await run_full_audit(subpath=subpath, workspace_root_str=str(WORKSPACE_ROOT)),
        max_chars=6000,
    )


@database_mcp.tool()
async def db_health_overview() -> str:
    """Ringkasan koneksi & ukuran database PostgreSQL."""
    denied = _enforce_tool("db_health_overview")
    if denied:
        return denied
    if not ro_pool:
        return "Read-only DB pool tidak tersedia."
    async with ro_pool.acquire() as conn:
        ver = await conn.fetchval("SELECT version()")
        size = await conn.fetchval("SELECT pg_size_pretty(pg_database_size(current_database()))")
        conns = await conn.fetchval("SELECT count(*) FROM pg_stat_activity")
    return f"Size={size}, ActiveConnections={conns}, Version={str(ver).split(',')[0]}"


@database_meta_mcp.tool()
async def inspect_catalog_metadata(schema_name: str = "public") -> str:
    """Inspeksi metadata tabel & kolom pada schema tertentu."""
    denied = _enforce_tool("inspect_catalog_metadata")
    if denied:
        return denied
    if not ro_pool:
        return "Read-only DB pool tidak tersedia."
    async with ro_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT table_name, column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = $1
            ORDER BY table_name, ordinal_position
            LIMIT 120
            """,
            schema_name,
        )
    return "\n".join(f"{r['table_name']}.{r['column_name']} ({r['data_type']})" for r in rows) or "Tidak ada tabel."


@code_mcp.tool()
async def list_workspace_files(subdir: str = ".") -> str:
    """Daftar file di /workspace."""
    denied = _enforce_tool("list_workspace_files")
    if denied:
        return denied
    target = (WORKSPACE_ROOT / subdir.lstrip("/")).resolve()
    if not str(target).startswith(str(WORKSPACE_ROOT.resolve())) or not target.exists():
        return "Path tidak valid."
    files = [str(p.relative_to(WORKSPACE_ROOT)) for p in sorted(target.rglob("*")) if p.is_file()][:120]
    return "\n".join(files) or "(kosong)"


@office_mcp.tool()
async def search_knowledge_base(query: str, owner_id: str = "global", top_k: int = 4) -> str:
    """Cari potongan dokumen knowledge base milik user & global (scope owner diambil dari actor)."""
    denied = _enforce_tool("search_knowledge_base")
    if denied:
        return denied
    actor = _ACTOR_CTX.get()
    if not actor:
        return "Akses RAG ditolak: konteks actor tidak tersedia (fail-closed)."
    if not rag_pool or not embedder:
        return "RAG pool belum siap."
    vec = (await asyncio.to_thread(lambda: [v.tolist() for v in embedder.embed([query])]))[0]
    q_vec = "[" + ",".join(f"{v:.6f}" for v in vec) + "]"
    async with rag_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT d.source, d.title, c.content
            FROM knowledge_chunks c
            JOIN knowledge_documents d ON d.id = c.document_id
            WHERE d.owner_id IN ('global', $1)
            ORDER BY c.embedding <=> $2::vector
            LIMIT $3
            """,
            actor,
            q_vec,
            max(1, min(top_k, 8)),
        )
    if not rows:
        return "Tidak ada dokumen relevan."
    return "\n\n".join(f"Sumber: {r['source']} ({r['title']})\n{r['content']}" for r in rows)


# --- Sandbox MCP untuk Semua User (TTL Repo Cache + Code Audit + Web Prober + Nuclei) ---
devsecops_sandbox_mcp = _make_mcp("devsecops-sandbox-mcp")
database_sandbox_mcp = _make_mcp("database-sandbox-mcp")

GITHUB_REPO_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
REPO_CACHE_ROOT = Path("/tmp/sbx-repo-cache")
REPO_CACHE_TTL_SEC = 1200
REPO_CACHE_MAX_ITEMS = 5

SKIP_DIRS = {
    ".git", "node_modules", "dist", "build", ".next", ".nuxt",
    "vendor", "__pycache__", ".venv", "venv", "coverage", ".cache",
}
SKIP_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".mp4", ".mov", ".avi", ".mp3", ".wav", ".pdf", ".zip", ".tar",
    ".gz", ".7z", ".woff", ".woff2", ".ttf", ".eot", ".otf", ".map",
}


def _prune_repo_cache() -> None:
    if not REPO_CACHE_ROOT.exists():
        return
    now = time.time()
    entries: list[tuple[float, Path]] = []
    for child in REPO_CACHE_ROOT.iterdir():
        if not child.is_dir():
            continue
        mtime = child.stat().st_mtime
        if now - mtime > REPO_CACHE_TTL_SEC:
            shutil.rmtree(child, ignore_errors=True)
        else:
            entries.append((mtime, child))
    entries.sort(key=lambda x: x[0], reverse=True)
    for _, stale_dir in entries[REPO_CACHE_MAX_ITEMS:]:
        shutil.rmtree(stale_dir, ignore_errors=True)


def _safe_extract_tar(tar: tarfile.TarFile, dest_dir: Path) -> int:
    dest_resolved = dest_dir.resolve()
    extracted_count = 0
    for member in tar.getmembers():
        if member.issym() or member.islnk():
            continue
        parts = Path(member.name).parts
        if any(part in SKIP_DIRS for part in parts):
            continue
        if member.isfile():
            lower_name = member.name.lower()
            if any(lower_name.endswith(ext) for ext in SKIP_EXTS):
                continue
            if lower_name.endswith((".min.js", ".min.css")) or member.size > 3 * 1024 * 1024:
                continue
        target_path = (dest_resolved / member.name).resolve()
        if not str(target_path).startswith(str(dest_resolved) + "/") and target_path != dest_resolved:
            raise ValueError("Archive path traversal terdeteksi.")
        tar.extract(member, path=dest_resolved)
        extracted_count += 1
        if extracted_count >= 5000:
            break
    return extracted_count


def _resolve_repo_root(src_dir: Path) -> Path:
    children = [c for c in src_dir.iterdir() if c.is_dir()]
    return children[0] if len(children) == 1 else src_dir


async def _ensure_cached_repo(repo_url: str, ref: str = "HEAD") -> tuple[Optional[Path], str, str, Optional[str]]:
    clean_url = repo_url.strip()
    m = GITHUB_REPO_RE.match(clean_url)
    if not m:
        return None, "", "", "URL tidak valid. Gunakan format `https://github.com/<owner>/<repo>`."
    owner, repo = m.group(1), m.group(2)
    clean_ref = re.sub(r"[^A-Za-z0-9._/-]", "", (ref or "HEAD").strip())[:64] or "HEAD"
    if ".." in clean_ref or clean_ref.startswith("/"):
        return None, owner, repo, "Ref/branch tidak valid."

    _prune_repo_cache()
    REPO_CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    cache_key = hashlib.sha256(f"{owner.lower()}/{repo.lower()}@{clean_ref}".encode()).hexdigest()[:16]
    cache_dir = REPO_CACHE_ROOT / cache_key
    src_dir = cache_dir / "src"
    ready_flag = cache_dir / ".ready"

    if ready_flag.exists() and src_dir.exists():
        cache_dir.touch()
        return _resolve_repo_root(src_dir), owner, repo, None

    shutil.rmtree(cache_dir, ignore_errors=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tar_path = cache_dir / "repo.tar.gz"
    src_dir.mkdir(parents=True, exist_ok=True)

    tarball_url = f"https://codeload.github.com/{owner}/{repo}/tar.gz/{urllib.parse.quote(clean_ref, safe='/')}"
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            async with client.stream("GET", tarball_url) as resp:
                if resp.status_code == 404:
                    shutil.rmtree(cache_dir, ignore_errors=True)
                    return None, owner, repo, f"Repository atau ref `{owner}/{repo}@{clean_ref}` tidak ditemukan atau private."
                if resp.status_code != 200:
                    shutil.rmtree(cache_dir, ignore_errors=True)
                    return None, owner, repo, f"Gagal mengunduh arsip repository (HTTP {resp.status_code})."

                total_read = 0
                with tar_path.open("wb") as f_out:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        total_read += len(chunk)
                        if total_read > MAX_ARCHIVE_BYTES:
                            shutil.rmtree(cache_dir, ignore_errors=True)
                            return None, owner, repo, "Ukuran repository melebihi batas aman 100MB."
                        f_out.write(chunk)

        with tarfile.open(tar_path, "r:gz") as tf:
            await asyncio.to_thread(_safe_extract_tar, tf, src_dir)
        tar_path.unlink(missing_ok=True)
        ready_flag.write_text("ok", encoding="utf-8")
        return _resolve_repo_root(src_dir), owner, repo, None
    except Exception as e:
        shutil.rmtree(cache_dir, ignore_errors=True)
        return None, owner, repo, f"Error memproses sandbox repo: {e}"


@devsecops_sandbox_mcp.tool()
async def audit_github_repo(repo_url: str, ref: str = "HEAD") -> str:
    """Audit repo GitHub publik (Gitleaks + Trivy fs + SAST patterns) secara paralel dengan cache 20 menit."""
    denied = _enforce_tool("audit_github_repo")
    if denied:
        return denied
    repo_root, owner, repo, err = await _ensure_cached_repo(repo_url, ref)
    if err or not repo_root:
        return err or "Gagal menyiapkan repo."

    gl, tv, sast = await asyncio.gather(
        run_gitleaks(repo_root, repo_root),
        run_trivy(repo_root, repo_root),
        run_sast_patterns(repo_root, repo_root),
    )
    return (
        f"### Sandbox Audit: `{owner}/{repo}` (ref: `{ref}`)\n\n"
        f"#### 1. Gitleaks Secret Scan\n```text\n{gl[:2200]}\n```\n\n"
        f"#### 2. Trivy Filesystem Scan\n```text\n{tv[:3500]}\n```\n\n"
        f"#### 3. SAST Pattern Scan\n{sast[:2500]}"
    )


@devsecops_sandbox_mcp.tool()
async def list_repo_files(repo_url: str, subdir: str = "", max_files: int = 80) -> str:
    """Daftar file kode dalam repo GitHub publik (cache sandbox) untuk pemetaan analisis kode."""
    denied = _enforce_tool("list_repo_files")
    if denied:
        return denied
    repo_root, owner, repo, err = await _ensure_cached_repo(repo_url)
    if err or not repo_root:
        return err or "Gagal menyiapkan repo."

    base = (repo_root / subdir.lstrip("/")).resolve()
    if not str(base).startswith(str(repo_root.resolve())) or not base.exists():
        return "Subdirektori tidak valid atau tidak ditemukan."

    cap = max(10, min(max_files, 120))
    files: list[str] = []
    for f in sorted(base.rglob("*")):
        if f.is_file():
            files.append(str(f.relative_to(repo_root)))
            if len(files) >= cap:
                break
    return compress_tool_output(
        f"Repo `{owner}/{repo}` ({len(files)} file ditampilkan):\n" + "\n".join(files),
        max_chars=4000,
    )


@devsecops_sandbox_mcp.tool()
async def search_repo_code(repo_url: str, pattern: str, max_matches: int = 25) -> str:
    """Cari pola kode/celah (regex) di seluruh source code repo GitHub publik secara hemat token."""
    denied = _enforce_tool("search_repo_code")
    if denied:
        return denied
    repo_root, owner, repo, err = await _ensure_cached_repo(repo_url)
    if err or not repo_root:
        return err or "Gagal menyiapkan repo."

    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        return f"Regex tidak valid: {e}"

    cap = max(5, min(max_matches, 40))

    def _search_sync() -> list[str]:
        hits: list[str] = []
        for f in sorted(repo_root.rglob("*")):
            if not f.is_file() or f.stat().st_size > 512_000:
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            rel = str(f.relative_to(repo_root))
            for idx, line in enumerate(text.splitlines(), start=1):
                if rx.search(line):
                    hits.append(f"{rel}:{idx}: {line.strip()[:140]}")
                    if len(hits) >= cap:
                        return hits
        return hits

    hits = await asyncio.to_thread(_search_sync)
    if not hits:
        return f"Tidak ditemukan kecocokan untuk `{pattern}` di `{owner}/{repo}`."
    return compress_tool_output(
        f"Hasil pencarian `{pattern}` di `{owner}/{repo}` ({len(hits)} match):\n" + "\n".join(hits),
        max_chars=4000,
    )


@devsecops_sandbox_mcp.tool()
async def read_repo_file(repo_url: str, file_path: str, start_line: int = 1, end_line: int = 120) -> str:
    """Baca potongan baris tertentu (maks. 150 baris) dari file di repo GitHub publik untuk code review keamanan."""
    denied = _enforce_tool("read_repo_file")
    if denied:
        return denied
    repo_root, _, _, err = await _ensure_cached_repo(repo_url)
    if err or not repo_root:
        return err or "Gagal menyiapkan repo."

    target = (repo_root / file_path.lstrip("/")).resolve()
    if not str(target).startswith(str(repo_root.resolve())) or not target.is_file():
        return f"File `{file_path}` tidak ditemukan."

    s_line = max(1, start_line)
    e_line = min(s_line + 149, max(s_line, end_line))
    lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
    selected = [f"{i}: {lines[i - 1]}" for i in range(s_line, min(e_line, len(lines)) + 1)]
    return compress_tool_output(
        f"### `{file_path}` (baris {s_line}-{min(e_line, len(lines))} dari {len(lines)})\n```\n"
        + "\n".join(selected) + "\n```",
        max_chars=5000,
    )


@devsecops_sandbox_mcp.tool()
async def audit_web_target(target_url: str, auth_ref: str = "") -> str:
    """Audit keamanan endpoint website publik (anti-SSRF): TLS, CSP parser, security headers, cookies, CORS, sensitive paths, 10 JS chunks & auto-probe API routes. Teruskan handle auth_ref (cred_*) jika tersedia di konteks."""
    denied = _enforce_tool("audit_web_target")
    if denied:
        return denied
    return compress_tool_output(
        await audit_web_target_async(target_url, auth_ref=auth_ref, owner_id=_ACTOR_CTX.get()),
        max_chars=6800,
    )


@devsecops_sandbox_mcp.tool()
async def probe_web_endpoint(target_url: str, method: str = "GET", checks: str = "methods,cors,reflection,headers,authz", auth_ref: str = "") -> str:
    """Uji aktif non-destruktif pada endpoint publik tertentu (AuthZ differential check, HTTP methods, CORS, header/cache, input reflection). Teruskan handle auth_ref (cred_*) jika tersedia."""
    denied = _enforce_tool("probe_web_endpoint")
    if denied:
        return denied
    return compress_tool_output(
        await probe_web_endpoint_async(
            target_url, method=method, checks=checks, auth_ref=auth_ref, owner_id=_ACTOR_CTX.get()
        ),
        max_chars=3400,
    )


@devsecops_sandbox_mcp.tool()
async def run_nuclei_scan(target_url: str, profile: str = "quick") -> str:
    """Jalankan ProjectDiscovery Nuclei secara terkurasi & ringan pada target publik. Profile: 'quick', 'api', atau 'cve'."""
    denied = _enforce_tool("run_nuclei_scan")
    if denied:
        return denied
    return compress_tool_output(
        await run_nuclei_scan_async(target_url, profile=profile),
        max_chars=5000,
    )


@database_sandbox_mcp.tool()
async def validate_sql_schema(sql_text: str) -> str:
    """Validasi skema DDL / SQL milik pengguna secara aman tanpa menyentuh database produksi."""
    denied = _enforce_tool("validate_sql_schema")
    if denied:
        return denied
    return compress_tool_output(validate_ddl_proposal(sql_text), max_chars=4000)


MCP_SERVERS = [
    infra_mcp,
    devsecops_mcp,
    database_mcp,
    database_meta_mcp,
    code_mcp,
    office_mcp,
    devsecops_sandbox_mcp,
    database_sandbox_mcp,
]

sub_apps = {
    "/infra": infra_mcp.streamable_http_app(),
    "/devsecops": devsecops_mcp.streamable_http_app(),
    "/database": database_mcp.streamable_http_app(),
    "/database-meta": database_meta_mcp.streamable_http_app(),
    "/code": code_mcp.streamable_http_app(),
    "/office": office_mcp.streamable_http_app(),
    "/devsecops-sandbox": devsecops_sandbox_mcp.streamable_http_app(),
    "/database-sandbox": database_sandbox_mcp.streamable_http_app(),
}

for mount_path, sub_app in sub_apps.items():
    app.mount(mount_path, sub_app)


# === Ephemeral Auth Guard Endpoints (Internal Gateway Only) ===
from fastapi import Header as _VaultHeader, HTTPException as _VaultHTTPException
from pydantic import BaseModel as _VaultBaseModel
import secrets as _vault_secrets


class _EphemeralAuthReq(_VaultBaseModel):
    owner_id: str
    target_url: str
    auth_header: str
    ttl_sec: int = 180


class _EphemeralLoginReq(_VaultBaseModel):
    owner_id: str
    login_url: str
    payload_json: str
    target_url: str = ""
    ttl_sec: int = 180


def _verify_internal_mcp_token(authorization: str | None) -> None:
    expected = os.getenv("MCP_AUTH_TOKEN", "").strip()
    if not expected:
        raise _VaultHTTPException(
            status_code=503, detail="MCP hub auth token belum dikonfigurasi (fail-closed)."
        )
    token = (authorization or "").replace("Bearer ", "", 1).strip()
    if not token or not _vault_secrets.compare_digest(token, expected):
        raise _VaultHTTPException(status_code=401, detail="Unauthorized internal MCP call")


def _verify_owner_binding(req_owner: str) -> str:
    """Pastikan owner_id pada body sesuai dengan actor dari header X-Actor-Id."""
    actor = _ACTOR_CTX.get()
    owner = (req_owner or "").strip().lower()
    if not actor:
        raise _VaultHTTPException(
            status_code=403, detail="Konteks actor tidak tersedia; binding kepemilikan gagal (fail-closed)."
        )
    if owner != actor:
        raise _VaultHTTPException(status_code=403, detail="owner_id tidak cocok dengan actor pemanggil.")
    return owner


@app.post("/internal/ephemeral-auth")
async def create_ephemeral_auth_endpoint(
    req: _EphemeralAuthReq,
    authorization: str | None = _VaultHeader(default=None),
):
    _verify_internal_mcp_token(authorization)
    owner = _verify_owner_binding(req.owner_id)
    try:
        return store_ephemeral_auth(owner, req.target_url, req.auth_header, req.ttl_sec)
    except ValueError as e:
        raise _VaultHTTPException(status_code=400, detail=str(e))


@app.post("/internal/ephemeral-login")
async def create_ephemeral_login_endpoint(
    req: _EphemeralLoginReq,
    authorization: str | None = _VaultHeader(default=None),
):
    _verify_internal_mcp_token(authorization)
    owner = _verify_owner_binding(req.owner_id)
    try:
        return await exchange_login_to_vault(
            owner, req.login_url, req.payload_json, req.target_url, req.ttl_sec
        )
    except ValueError as e:
        raise _VaultHTTPException(status_code=400, detail=str(e))


@app.delete("/internal/ephemeral-auth/{auth_ref}")
async def delete_ephemeral_auth_endpoint(
    auth_ref: str,
    authorization: str | None = _VaultHeader(default=None),
):
    _verify_internal_mcp_token(authorization)
    owner = _ACTOR_CTX.get()
    if not owner:
        raise _VaultHTTPException(
            status_code=403, detail="Konteks actor tidak tersedia; revoke ditolak (fail-closed)."
        )
    return {"revoked": revoke_ephemeral_auth(auth_ref, owner_id=owner)}
