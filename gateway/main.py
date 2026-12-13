import asyncio
import csv
import inspect
import io
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

import asyncpg
import httpx
import redis.asyncio as aioredis
import yaml
from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.mcp import MCPServerStreamableHTTP
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart, UserPromptPart

from llm_providers import (
    GatewayModelError,
    LLMRegistry,
    ProviderSpec,
    close_http_clients,
    failure_from,
    provider_kind_of,
)
import compat
from billing import BillingManager, PLAN_LIMITS, default_plan
from workbench import WorkbenchManager, chunk_text, score_results
from workbench_page import render_workbench_html
from observability import match_expected, render_prometheus
from office_rag import build_rag_router, embed_texts, prefetch_office_context
from optimization import (
    cache_eligible,
    compress_context,
    estimate_cost,
    fallback_info,
    intelligent_route,
    load_pricing,
    prune_history,
)
from mcp_registry import MCPRegistry, role_allowed
from observability import render_prometheus
from runtime import (
    Step,
    assess_output_quality,
    build_memory_block,
    decompose_heuristic,
    should_decompose,
)
from rbac import AuthenticatedActor, DEFAULT_ROLE_LIMITS, ROLE_POLICIES, enforce_domain_and_mode
from tenants import TenantManager

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("agent-gateway")

APP_VERSION = "2.18.0"
GATEWAY_API_KEY = os.getenv("GATEWAY_API_KEY", "").strip()
MCP_AUTH_TOKEN = os.getenv("MCP_AUTH_TOKEN", "").strip()
MCP_BASE_URL = os.getenv("MCP_BASE_URL", "http://mcp-hub:8001").rstrip("/")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0").strip()
SKILLS_DIR = Path(os.getenv("SKILLS_DIR", "/app/skills"))
STATIC_WEB_DIR = Path(os.getenv("STATIC_WEB_DIR", "/app/web_dist"))

# Provider LLM dibaca oleh llm_providers (LLM_BASE_URL/LLM_API_KEY,
# ANTHROPIC_BASE_URL/ANTHROPIC_API_KEY, dan LLM_PROVIDERS).

DEFAULT_GENERAL_CHAIN = ["deepseek-v4-pro", "deepseek-v4-flash", "glm-5.3-flash"]
DEFAULT_FAST_CHAIN = ["deepseek-v4-flash", "glm-5.3-flash", "deepseek-v4-pro"]
DEFAULT_CODE_CHAIN = ["mimo-v2.6-pro", "mimo-v2.6-flash", "deepseek-v4-pro"]
DEFAULT_OFFENSIVE_CHAIN = ["deepseek-v4.1-flash-1017-uncensored", "glm-5.3-flash-uncensored", "glm-5.3-uncensored"]


def _parse_chain(env_key: str, default: list[str]) -> list[str]:
    raw = os.getenv(env_key, "").strip()
    if not raw:
        return default
    items = [x.strip() for x in raw.split(",") if x.strip()]
    return items or default


ROUTER_CHAIN = _parse_chain("ROUTER_MODELS", DEFAULT_FAST_CHAIN)
WORKER_CHAIN = _parse_chain("WORKER_MODELS", DEFAULT_GENERAL_CHAIN)
FAST_CHAIN = _parse_chain("FAST_MODELS", DEFAULT_FAST_CHAIN)
CODE_CHAIN = _parse_chain("CODE_MODELS", DEFAULT_CODE_CHAIN)
OFFENSIVE_CHAIN = _parse_chain("OFFENSIVE_MODELS", DEFAULT_OFFENSIVE_CHAIN)

DEFAULT_REASONING_EFFORT = os.getenv("DEFAULT_REASONING_EFFORT", "none")
DEEP_REASONING_EFFORT = os.getenv("DEEP_REASONING_EFFORT", "low")
MAX_HISTORY_TURNS = int(os.getenv("MAX_HISTORY_TURNS", "3"))
AGENT_RUN_TIMEOUT = float(os.getenv("AGENT_RUN_TIMEOUT", "600"))

# Token optimization
SEMANTIC_CACHE_ENABLED = os.getenv("SEMANTIC_CACHE_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
SEMANTIC_CACHE_TTL_SEC = int(os.getenv("SEMANTIC_CACHE_TTL_SEC", "86400"))
SEMANTIC_CACHE_THRESHOLD = float(os.getenv("SEMANTIC_CACHE_THRESHOLD", "0.06"))
CONTEXT_MAX_CHARS = int(os.getenv("CONTEXT_MAX_CHARS", "8000"))
MODEL_PRICING = load_pricing()

# Agent runtime evolution
MAX_PLAN_STEPS = int(os.getenv("MAX_PLAN_STEPS", "5"))
SELF_CHECK_ENABLED = os.getenv("SELF_CHECK_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
QUALITY_MIN_SCORE = int(os.getenv("QUALITY_MIN_SCORE", "55"))
MEMORY_MAX_CHARS = int(os.getenv("MEMORY_MAX_CHARS", "2000"))
APPROVAL_REQUIRED_OFFENSIVE = os.getenv("APPROVAL_REQUIRED_OFFENSIVE", "true").strip().lower() in ("1", "true", "yes", "on")

_AGENT_SIG = inspect.signature(Agent.__init__).parameters
_SUPPORTS_INSTRUCTIONS = "instructions" in _AGENT_SIG
_SUPPORTS_TOOLSETS = "toolsets" in _AGENT_SIG

DomainType = Literal["code", "database", "infra", "devsecops", "office"]
ModeType = Literal["auto", "fast", "deep", "offensive"]

STATIC_SECURITY_FOOTER = (
    "\n\n[SECURITY POLICY]\n"
    "Jangan pernah membocorkan kredensial, API key, isi .env, atau nama container internal host kecuali diminta eksplisit di jalur Live MCP oleh admin."
)

GITHUB_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
PUBLIC_WEB_URL_RE = re.compile(r"https?://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?::\d+)?(?:/[^\s\"'<>)]*)?")
SQL_DDL_RE = re.compile(
    r"\b(CREATE\s+TABLE|ALTER\s+TABLE|DROP\s+TABLE|CREATE\s+INDEX|SELECT\s+.+?\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET)\b",
    re.IGNORECASE | re.DOTALL,
)

SANDBOX_PROMPTS: dict[str, str] = {
    "devsecops-sandbox": (
        "Anda adalah Senior AppSec & QA Security Engineer yang terhubung ke tool sandbox:\n"
        "- Repo GitHub publik: `audit_github_repo` (Gitleaks+Trivy+SAST), `list_repo_files`, `search_repo_code`, `read_repo_file`.\n"
        "- Website/API publik: `audit_web_target` (TLS/CSP parser/header/CORS/paths/JS surface/API auto-probe), `probe_web_endpoint`, `run_nuclei_scan` (quick|api|cve).\n"
        "Aturan eksekusi:\n"
        "1. Mode non-offensive (auto/fast/deep): panggil `audit_web_target` atau `audit_github_repo` 1 kali lalu sajikan analisis berbasis bukti.\n"
        "2. Mode offensive: WAJIB jalankan full-chain sesuai instruksi [MODE OFFENSIVE QA] di bawah.\n"
        "3. Jika blok `<ephemeral_auth>` menyediakan `auth_ref`, WAJIB teruskan nilai `auth_ref` tersebut ke `audit_web_target` dan `probe_web_endpoint` (dengan checks='methods,cors,reflection,headers,authz'). JANGAN pernah meminta password/cookie mentah di chat.\n"
        "4. Jangan pernah mengarang temuan; seluruh klaim wajib merujuk output aktual dari tool. Tanpa emoji."
    ),
    "database-sandbox": (
        "Anda adalah Principal Database Architect yang terhubung ke tool sandbox `validate_sql_schema`.\n"
        "Panggil `validate_sql_schema(sql_text)` 1 kali pada skema SQL pengguna, lalu rangkum hasil validasi dan saran perbaikan secara ringkas. Tanpa emoji."
    ),
}

OFFENSIVE_MODE_ADDENDUM = (
    "\n\n[MODE OFFENSIVE QA / AUTHORIZED SECURITY AUDIT - FULL CHAIN]\n"
    "Saat mengaudit target URL website publik, JALANKAN RANGKAIAN FULL-CHAIN secara otomatis sebelum menulis laporan akhir:\n"
    "1. Panggil `audit_web_target(target_url)` untuk memetakan TLS, isi CSP, header, cookie, sensitive paths, JS chunks, dan auto-probe endpoint API.\n"
    "2. Panggil `probe_web_endpoint` pada URL utama dan endpoint API aktual hasil temuan (jika rute SPA `/auth/*` mengembalikan 404/HTML, uji versi `/api/auth/*` dengan `checks='methods,cors,headers,authz'` dan teruskan `auth_ref`).\n"
    "3. Panggil `run_nuclei_scan(target_url, profile='quick')` MAKSIMAL 1 kali (gunakan profile='api' jika target dominan REST/GraphQL/Swagger; JANGAN ulangi profile lain jika timeout atau kosong).\n"
    "\nStruktur laporan akhir WAJIB memuat bagian berikut secara konkret dan padat:\n"
    "1. **Ringkasan Eksekutif & Tech Stack** (WAF/CDN, TLS, fingerprint, permukaan serang yang terdeteksi).\n"
    "2. **Tabel Bukti Teknis (Evidence)** — tampilkan nilai aktual CSP + hasil bedah directive-nya, status sensitive paths, daftar endpoint API & status HTTP dari probing, hasil active probe, dan ringkasan output Nuclei.\n"
    "3. **Temuan Terverifikasi (CRITICAL -> HIGH -> MEDIUM -> LOW -> INFO)** — untuk setiap temuan sertakan Bukti Aktual, Dampak Risiko, dan Remediasi Teknis (config/header/kode).\n"
    "   ATURAN KALIBRASI KETAT:\n"
    "   - Endpoint yang hanya merespons 405 saat GET (belum diuji POST/PUT/DELETE) DILARANG dinaikkan menjadi Temuan Terverifikasi CRITICAL/HIGH/MEDIUM; masukkan ke bagian **Coverage Gap / Perlu Uji Manual**.\n"
    "   - Untuk audit cookie sesi, WAJIB rujuk `login_set_cookie_audit` di `<ephemeral_auth>`; jangan mengklaim cookie sesi aman bila hanya memeriksa halaman root SPA.\n"
    "   - Jangan menebak framework/runtime backend kecuali ada header/fingerprint eksplisit; tandai sebagai spekulasi bila tidak ada bukti.\n"
    "   - Pada skenario curl manual, JANGAN menuliskan handle `cred_*` (handle otomatis dihapus setelah turn selesai).\n"
    "4. **Rekomendasi Uji Manual Lanjutan (Authorized QA)** — susun 3-5 skenario pengujian terarah yang relevan dengan attack surface aktual target (mis. AuthZ/IDOR pada endpoint API terdeteksi, bypass CSP/CORS, rate-limit, session handling) lengkap dengan perintah `curl` verifikasi yang aman dan non-destruktif."
)

db_pool: Optional[asyncpg.Pool] = None
redis_client: Optional[aioredis.Redis] = None
skills_cache: dict[str, dict[str, Any]] = {}
tenant_manager = TenantManager(GATEWAY_API_KEY)
mcp_registry = MCPRegistry(lambda: db_pool, MCP_BASE_URL, MCP_AUTH_TOKEN)
billing = BillingManager(lambda: db_pool)
workbench = WorkbenchManager(lambda: db_pool)


def _load_skills() -> dict[str, dict[str, Any]]:
    loaded: dict[str, dict[str, Any]] = {}
    if SKILLS_DIR.exists():
        for f in sorted(SKILLS_DIR.glob("*.yaml")):
            data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            name = data.get("name") or f.stem
            loaded[name] = data
    return loaded


llm_registry = LLMRegistry.from_env()


def _log_provider_summary() -> None:
    info = llm_registry.health()
    if not info["ready"]:
        logger.error(
            "Tidak ada provider LLM dengan API key valid. Isi LLM_API_KEY (atau ANTHROPIC_API_KEY / "
            "LLM_PROVIDERS) di .env, lalu jalankan `docker compose up -d --force-recreate agent-gateway`."
        )
    for p in info["providers"]:
        logger.info(
            "Provider '%s' (kind=%s, base_url=%s, key=%s, siap=%s)",
            p["name"], p["kind"], p["base_url"], p["api_key"], p["key_configured"],
        )


_log_provider_summary()


def _build_model_chain(names: list[str]) -> Any:
    return llm_registry.build_chain(names)


router_model = _build_model_chain(ROUTER_CHAIN)
worker_model = _build_model_chain(WORKER_CHAIN)
fast_model = _build_model_chain(FAST_CHAIN)
code_model = _build_model_chain(CODE_CHAIN)
offensive_model = _build_model_chain(OFFENSIVE_CHAIN)


def _select_worker_model(
    domain: str, mode: ModeType, task: str = "", context_len: int = 0
) -> tuple[Any, str, Any, list[str]]:
    decision = intelligent_route(domain, mode, task, context_len)
    mapping: dict[str, tuple[Any, list[str]]] = {
        "offensive": (offensive_model, OFFENSIVE_CHAIN),
        "code": (code_model, CODE_CHAIN),
        "worker": (worker_model, WORKER_CHAIN),
        "fast": (fast_model, FAST_CHAIN),
    }
    model, chain = mapping.get(decision.tier, (worker_model, WORKER_CHAIN))
    return model, chain[0], decision, chain


def _routing_payload(decision: Any) -> dict[str, Any]:
    return {"tier": decision.tier, "reason": decision.reason, "strategy": "heuristic"}


def _turn_model_settings(domain: str, mode: ModeType, model: Any = None) -> dict[str, Any]:
    if mode == "fast":
        max_tok = 2048
    elif domain == "office":
        max_tok = 1536
    elif domain == "code" or mode in ("deep", "offensive"):
        max_tok = 5120
    else:
        max_tok = 3200
    effort = DEEP_REASONING_EFFORT if mode == "deep" else DEFAULT_REASONING_EFFORT
    settings: dict[str, Any] = {"max_tokens": max_tok}
    # extra_body["reasoning_effort"] hanya dikenal endpoint ChatCompletion
    # (OpenAI-compatible); endpoint Anthropic akan menolaknya.
    if effort and effort.lower() != "none" and provider_kind_of(model) != "anthropic":
        settings["extra_body"] = {"reasoning_effort": effort}
    return settings


def _extract_usage(usage_obj: Any) -> tuple[int, int, int, int]:
    if not usage_obj:
        return 0, 0, 0, 0
    in_tok = int(getattr(usage_obj, "input_tokens", None) or getattr(usage_obj, "request_tokens", None) or 0)
    out_tok = int(getattr(usage_obj, "output_tokens", None) or getattr(usage_obj, "response_tokens", None) or 0)
    tot = int(getattr(usage_obj, "total_tokens", None) or (in_tok + out_tok))
    details = getattr(usage_obj, "details", None) or {}
    reasoning = int(details.get("reasoning_tokens", 0)) if isinstance(details, dict) else 0
    return in_tok, out_tok, tot, reasoning


def _extract_burned_tokens(exc: Exception) -> int:
    m = re.search(r"total_tokens=(\d+)", str(exc))
    return int(m.group(1)) if m else 0


def _resolved_model_name(result: Any, fallback: str) -> str:
    """Nama model yang benar-benar menjawab (bukan sekadar model pertama di chain)."""
    candidates: list[Any] = []
    try:
        candidates.append(getattr(result, "response", None))
    except Exception:
        pass
    candidates.append(result)
    for obj in candidates:
        if obj is None:
            continue
        try:
            name = getattr(obj, "model_name", None)
        except Exception:
            continue
        if isinstance(name, str) and name.strip():
            return name.strip()
    return fallback


def _make_agent(
    model: Any,
    prompt: str,
    mcp_server: Optional[MCPServerStreamableHTTP] = None,
    extra_servers: Optional[list[Any]] = None,
) -> Agent:
    kwargs: dict[str, Any] = {"instructions": prompt} if _SUPPORTS_INSTRUCTIONS else {"system_prompt": prompt}
    servers: list[Any] = []
    if mcp_server is not None:
        servers.append(mcp_server)
    if extra_servers:
        servers.extend(extra_servers)
    if servers:
        if _SUPPORTS_TOOLSETS:
            kwargs["toolsets"] = servers
        else:
            kwargs["mcp_servers"] = servers
    return Agent(model, **kwargs)


def _extract_last_target(history: list[ModelMessage]) -> tuple[Optional[str], Optional[str]]:
    for msg in reversed(history):
        for part in getattr(msg, "parts", []) or []:
            content = getattr(part, "content", None)
            if not isinstance(content, str):
                continue
            gh = GITHUB_URL_RE.search(content)
            if gh:
                return "github", gh.group(0).rstrip(".,)")
            for m in PUBLIC_WEB_URL_RE.finditer(content):
                u = m.group(0).rstrip(".,)")
                if "github.com/" not in u:
                    return "web", u
    return None, None


def _detect_sandbox_mount(
    domain: str,
    task: str,
    context_data: str,
    use_tools: bool,
    mode: str,
    history: list[ModelMessage],
) -> tuple[Optional[str], Optional[str]]:
    if use_tools:
        return None, None
    combined = f"{task}\n{context_data}"
    if domain == "devsecops" or mode == "offensive":
        gh = GITHUB_URL_RE.search(combined)
        if gh:
            return "devsecops-sandbox", f"Active GitHub repo target: {gh.group(0).rstrip('.,)')}"
        for m in PUBLIC_WEB_URL_RE.finditer(combined):
            u = m.group(0).rstrip(".,)")
            if "github.com/" not in u:
                return "devsecops-sandbox", f"Active Web target: {u}"
        kind, prev_url = _extract_last_target(history)
        if prev_url:
            label = "Active GitHub repo target (from session)" if kind == "github" else "Active Web target (from session)"
            return "devsecops-sandbox", f"{label}: {prev_url}"
    if domain == "database" and SQL_DDL_RE.search(combined):
        return "database-sandbox", None
    return None, None


async def _init_gateway_tables() -> None:
    if not db_pool:
        return
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_sessions (
                session_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                domain TEXT NOT NULL DEFAULT 'code',
                title TEXT NOT NULL DEFAULT 'Sesi Baru',
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_messages (
                id BIGSERIAL PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_audit_logs (
                id BIGSERIAL PRIMARY KEY,
                actor_id TEXT NOT NULL,
                role_used TEXT NOT NULL,
                session_id TEXT,
                domain TEXT,
                execution_path TEXT,
                worker_model_used TEXT,
                task_preview TEXT,
                status TEXT NOT NULL,
                http_status INT NOT NULL DEFAULT 200,
                error_detail TEXT,
                latency_ms INT NOT NULL DEFAULT 0,
                worker_input_tokens INT NOT NULL DEFAULT 0,
                worker_output_tokens INT NOT NULL DEFAULT 0,
                total_tokens INT NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        # Phase 2: kolom & tabel observability (idempotent pada pg16).
        await conn.execute(
            "ALTER TABLE agent_audit_logs ADD COLUMN IF NOT EXISTS tool_calls TEXT"
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_usage_events (
                id BIGSERIAL PRIMARY KEY,
                actor_id TEXT NOT NULL,
                session_id TEXT,
                domain TEXT,
                stage TEXT NOT NULL,
                model_used TEXT,
                input_tokens INT NOT NULL DEFAULT 0,
                output_tokens INT NOT NULL DEFAULT 0,
                reasoning_tokens INT NOT NULL DEFAULT 0,
                total_tokens INT NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_events (
                id BIGSERIAL PRIMARY KEY,
                actor_id TEXT NOT NULL,
                query_preview TEXT,
                chunks_retrieved INT NOT NULL DEFAULT 0,
                embed_ms INT NOT NULL DEFAULT 0,
                retrieve_ms INT NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        # Phase 3: cost tracking + semantic cache.
        await conn.execute(
            "ALTER TABLE llm_usage_events ADD COLUMN IF NOT EXISTS cost_usd NUMERIC(14,8) NOT NULL DEFAULT 0"
        )
        await conn.execute(
            "ALTER TABLE llm_usage_events ADD COLUMN IF NOT EXISTS attempt INT NOT NULL DEFAULT 1"
        )
        await conn.execute(
            "ALTER TABLE llm_usage_events ADD COLUMN IF NOT EXISTS fallback_used BOOLEAN NOT NULL DEFAULT FALSE"
        )
        await conn.execute(
            "ALTER TABLE agent_audit_logs ADD COLUMN IF NOT EXISTS cost_usd NUMERIC(14,8) NOT NULL DEFAULT 0"
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS semantic_cache (
                id BIGSERIAL PRIMARY KEY,
                owner_id TEXT NOT NULL,
                domain TEXT NOT NULL,
                mode TEXT NOT NULL,
                query_text TEXT NOT NULL,
                embedding vector,
                response TEXT NOT NULL,
                response_meta JSONB,
                hits INT NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                expires_at TIMESTAMPTZ NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_semantic_cache_scope
            ON semantic_cache (owner_id, domain, mode, expires_at)
            """
        )
        # Phase 4: execution lifecycle + persistent memory.
        await conn.execute(
            "ALTER TABLE agent_audit_logs ADD COLUMN IF NOT EXISTS run_id TEXT"
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_runs (
                run_id TEXT PRIMARY KEY,
                actor_id TEXT NOT NULL,
                session_id TEXT,
                domain TEXT NOT NULL,
                mode TEXT NOT NULL,
                plan JSONB,
                state TEXT NOT NULL,
                error_detail TEXT,
                started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_memory (
                owner_id TEXT NOT NULL,
                domain TEXT NOT NULL,
                key TEXT NOT NULL,
                content TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (owner_id, domain, key)
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_approvals (
                approval_id TEXT PRIMARY KEY,
                actor_id TEXT NOT NULL,
                domain TEXT,
                mode TEXT NOT NULL,
                target TEXT,
                reason TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                expires_at TIMESTAMPTZ NOT NULL,
                decided_at TIMESTAMPTZ
            )
            """
        )


async def _load_history(owner_id: str, session_id: str, domain: str) -> list[ModelMessage]:
    if not db_pool or not session_id:
        return []
    budget_chars = 12000 if domain == "code" else 6000
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT m.role, m.content
            FROM agent_messages m
            JOIN agent_sessions s ON s.session_id = m.session_id
            WHERE m.session_id = $1 AND s.owner_id = $2
            ORDER BY m.id DESC
            LIMIT $3
            """,
            session_id,
            owner_id,
            MAX_HISTORY_TURNS * 2,
        )
    turns = [(str(r["role"]), r["content"] or "") for r in reversed(rows)]
    pruned = prune_history(turns, budget_chars)
    msgs: list[ModelMessage] = []
    for role, content in pruned:
        if role == "user":
            msgs.append(ModelRequest(parts=[UserPromptPart(content=content[:4000])]))
        else:
            msgs.append(ModelResponse(parts=[TextPart(content=content[:10000 if domain == "code" else 2400])]))
    return msgs


async def _save_turn(owner_id: str, session_id: str, domain: str, user_text: str, assistant_text: str) -> None:
    if not db_pool or not session_id:
        return
    title = user_text.strip().splitlines()[0][:64] or "Sesi Baru"
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO agent_sessions (session_id, owner_id, domain, title, updated_at)
            VALUES ($1, $2, $3, $4, NOW())
            ON CONFLICT (session_id) DO UPDATE SET domain = EXCLUDED.domain, updated_at = NOW()
            """,
            session_id,
            owner_id,
            domain,
            title,
        )
        await conn.execute(
            "INSERT INTO agent_messages (session_id, role, content) VALUES ($1, 'user', $2)",
            session_id,
            user_text,
        )
        await conn.execute(
            "INSERT INTO agent_messages (session_id, role, content) VALUES ($1, 'assistant', $2)",
            session_id,
            assistant_text,
        )


async def _log_audit(
    *,
    actor: AuthenticatedActor,
    session_id: str,
    domain: str,
    execution_path: str,
    model_used: str,
    task: str,
    status: str,
    http_status: int,
    latency_ms: int,
    in_tok: int = 0,
    out_tok: int = 0,
    total_tok: int = 0,
    error_detail: Optional[str] = None,
    tool_calls: Optional[list[str]] = None,
    cost_usd: float = 0.0,
    run_id: Optional[str] = None,
) -> None:
    if not db_pool:
        return
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO agent_audit_logs
                    (actor_id, role_used, session_id, domain, execution_path, worker_model_used,
                     task_preview, status, http_status, error_detail, latency_ms,
                     worker_input_tokens, worker_output_tokens, total_tokens, tool_calls, cost_usd, run_id)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17)
                """,
                actor.user_id,
                actor.role,
                session_id,
                domain,
                execution_path,
                model_used,
                task[:160],
                status,
                http_status,
                error_detail,
                latency_ms,
                in_tok,
                out_tok,
                total_tok,
                json.dumps(tool_calls or []),
                cost_usd,
                run_id,
            )
    except Exception as e:
        logger.warning("Audit log error: %s", e)


async def _log_llm_usage(
    *,
    actor: AuthenticatedActor,
    stage: str,
    domain: str,
    session_id: str = "",
    model_used: str = "",
    in_tok: int = 0,
    out_tok: int = 0,
    reasoning_tok: int = 0,
    total_tok: int = 0,
    cost_usd: float = 0.0,
    attempt: int = 1,
    fallback_used: bool = False,
    billing_mode: str = "platform",
    provider: str = "",
) -> None:
    """Event usage LLM terpadu (router/worker/tool-turn) untuk akuntansi biaya."""
    if not db_pool:
        return
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO llm_usage_events
                    (actor_id, session_id, domain, stage, model_used,
                     input_tokens, output_tokens, reasoning_tokens, total_tokens,
                     cost_usd, attempt, fallback_used, billing_mode, provider)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
                """,
                actor.user_id,
                session_id,
                domain,
                stage,
                model_used,
                in_tok,
                out_tok,
                reasoning_tok,
                total_tok,
                cost_usd,
                attempt,
                fallback_used,
                billing_mode,
                provider or None,
            )
    except Exception as e:
        logger.warning("LLM usage log error: %s", e)


async def _log_rag_event(
    actor: AuthenticatedActor,
    query: str,
    chunks: int,
    embed_ms: int,
    retrieve_ms: int,
) -> None:
    if not db_pool:
        return
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO rag_events
                    (actor_id, query_preview, chunks_retrieved, embed_ms, retrieve_ms)
                VALUES ($1,$2,$3,$4,$5)
                """,
                actor.user_id,
                (query or "")[:160],
                chunks,
                embed_ms,
                retrieve_ms,
            )
    except Exception as e:
        logger.warning("RAG event log error: %s", e)


def _extract_tool_calls(messages: list) -> list[str]:
    """Ambil urutan nama tool yang dipanggil agent dari riwayat pesan."""
    calls: list[str] = []
    try:
        for msg in messages or []:
            for part in getattr(msg, "parts", []) or []:
                if isinstance(part, ToolCallPart):
                    calls.append(str(part.tool_name))
    except Exception:
        return calls
    return calls


def _cost_and_fallback(model_name: str, chain: list[str], in_tok: int, out_tok: int) -> tuple[float, int, bool]:
    cost = estimate_cost(model_name, in_tok, out_tok, MODEL_PRICING)
    attempt, used_fallback = fallback_info(model_name, chain)
    return cost, attempt, used_fallback


def _cache_query_text(domain: str, task: str, context_data: str) -> str:
    return f"{domain}|{task.strip()}\n{context_data.strip()}"[:4000]


async def _semantic_cache_lookup(actor: AuthenticatedActor, text: str, domain: str, mode: str) -> Optional[dict]:
    """Cari jawaban cache semantik yang ter-scope ke tenant (owner_id+domain+mode)."""
    if not SEMANTIC_CACHE_ENABLED or not db_pool or not MCP_AUTH_TOKEN:
        return None
    try:
        vecs = await embed_texts(MCP_BASE_URL, MCP_AUTH_TOKEN, [text])
        if not vecs:
            return None
        q_vec = "[" + ",".join(f"{v:.6f}" for v in vecs[0]) + "]"
        async with db_pool.acquire() as conn:
            await conn.execute("DELETE FROM semantic_cache WHERE expires_at <= NOW()")
            row = await conn.fetchrow(
                """
                SELECT id, response, response_meta, (embedding <=> $1::vector) AS distance
                FROM semantic_cache
                WHERE owner_id = $2 AND domain = $3 AND mode = $4 AND expires_at > NOW()
                ORDER BY embedding <=> $1::vector
                LIMIT 1
                """,
                q_vec,
                actor.user_id,
                domain,
                mode,
            )
            if not row:
                return None
            distance = float(row["distance"]) if row["distance"] is not None else 1.0
            if distance > SEMANTIC_CACHE_THRESHOLD:
                return None
            await conn.execute("UPDATE semantic_cache SET hits = hits + 1 WHERE id = $1", row["id"])
    except Exception as e:
        logger.warning("Semantic cache lookup error: %s", e)
        return None
    meta = row["response_meta"]
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except Exception:
            meta = {}
    return {"response": row["response"], "meta": meta or {}, "distance": distance}


async def _semantic_cache_store(
    actor: AuthenticatedActor, text: str, domain: str, mode: str, response: str, meta: dict
) -> None:
    if not SEMANTIC_CACHE_ENABLED or not db_pool or not MCP_AUTH_TOKEN or not response.strip():
        return
    try:
        vecs = await embed_texts(MCP_BASE_URL, MCP_AUTH_TOKEN, [text])
        if not vecs:
            return
        q_vec = "[" + ",".join(f"{v:.6f}" for v in vecs[0]) + "]"
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO semantic_cache
                    (owner_id, domain, mode, query_text, embedding, response, response_meta, expires_at)
                VALUES ($1,$2,$3,$4,$5::vector,$6,$7, NOW() + make_interval(secs => $8))
                """,
                actor.user_id,
                domain,
                mode,
                text[:2000],
                q_vec,
                response,
                json.dumps(meta),
                SEMANTIC_CACHE_TTL_SEC,
            )
    except Exception as e:
        logger.warning("Semantic cache store error: %s", e)


# ---- Agent Runtime Evolution (Phase 4) ----

def _new_run_id() -> str:
    return f"run_{secrets.token_hex(6)}"


async def _create_run(actor: AuthenticatedActor, session_id: str, domain: str, mode: str, step_titles: list[str]) -> str:
    run_id = _new_run_id()
    if not db_pool:
        return run_id
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO agent_runs (run_id, actor_id, session_id, domain, mode, plan, state)
                VALUES ($1,$2,$3,$4,$5,$6,'planned')
                """,
                run_id, actor.user_id, session_id, domain, mode, json.dumps(step_titles),
            )
    except Exception as e:
        logger.warning("create_run error: %s", e)
    return run_id


async def _update_run_state(run_id: Optional[str], state: str, error: Optional[str] = None) -> None:
    if not db_pool or not run_id:
        return
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE agent_runs SET state=$1, error_detail=$2, updated_at=NOW() WHERE run_id=$3",
                state, error, run_id,
            )
    except Exception as e:
        logger.warning("update_run_state error: %s", e)


async def _load_memory_block(actor: AuthenticatedActor, domain: str) -> str:
    """Persistent memory lintas sesi milik tenant (scope domain + global)."""
    if not db_pool:
        return ""
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT key, content FROM agent_memory
                WHERE owner_id = $1 AND (domain = $2 OR domain = 'global')
                ORDER BY updated_at DESC
                LIMIT 20
                """,
                actor.user_id, domain,
            )
        return build_memory_block([(r["key"], r["content"]) for r in rows], MEMORY_MAX_CHARS)
    except Exception as e:
        logger.warning("memory load error: %s", e)
        return ""


PLANNER_INSTRUCTIONS = (
    "Anda adalah perencana tugas. Pecah tugas berikut menjadi 2-5 langkah berurutan yang konkret. "
    "Jawab HANYA JSON array of strings, masing-masing satu langkah singkat. "
    "Tanpa penjelasan, tanpa markdown. "
    "Contoh: [\"Analisis struktur database\", \"Tulis DDL tabel baru\", \"Tambahkan index FK\"]"
)


async def _plan_task(actor: AuthenticatedActor, req: "AgentRunRequest", domain: str) -> tuple[list[Step], Optional[str]]:
    """Planner: dekomposisi LLM bila tugas multi-langkah; fallback heuristik offline."""
    if not should_decompose(req.mode, req.task):
        return [Step(0, req.task.strip()[:80], req.task)], None
    try:
        planner = _make_agent(fast_model, PLANNER_INSTRUCTIONS)
        res = await asyncio.wait_for(
            planner.run(req.task[:1200], model_settings={"max_tokens": 300}),
            timeout=30,
        )
        raw = str(res.output).strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
        parsed = json.loads(raw)
        if not isinstance(parsed, list) or not parsed:
            raise ValueError("bukan list")
        steps = [Step(i, str(s)[:120], str(s)) for i, s in enumerate(parsed[:MAX_PLAN_STEPS]) if str(s).strip()]
        if not steps:
            raise ValueError("kosong")
        p_in, p_out, p_tot, p_reason = _extract_usage(res.usage())
        await _log_llm_usage(
            actor=actor, stage="planner", domain=domain, session_id=req.session_id,
            model_used=_resolved_model_name(res, FAST_CHAIN[0]),
            in_tok=p_in, out_tok=p_out, reasoning_tok=p_reason, total_tok=p_tot,
        )
        return steps, _resolved_model_name(res, FAST_CHAIN[0])
    except Exception as e:
        logger.warning("Planner LLM gagal, fallback heuristik: %s", e)
        return decompose_heuristic(req.task, MAX_PLAN_STEPS), None


async def _execute_plan_steps(
    *,
    actor: AuthenticatedActor,
    req: "AgentRunRequest",
    domain: str,
    system_prompt: str,
    mcp: Optional[MCPServerStreamableHTTP],
    limits: UsageLimits,
    settings: dict,
    model: Any,
    model_name: str,
    steps: list[Step],
    run_id: Optional[str] = None,
    on_step=None,
    extra_servers: Optional[list[Any]] = None,
) -> dict:
    """Eksekusi multi-langkah terbatas: retry 1x, self-check kualitas, agregasi usage."""
    await _update_run_state(run_id, "executing")
    all_tool_calls: list[str] = []
    texts: list[str] = []
    tot_in = tot_out = tot_tok = tot_reason = 0
    recovered = False
    memory_block = await _load_memory_block(actor, domain)

    for step in steps:
        if await _is_cancelled(run_id):
            raise RunCancelled("Run dibatalkan oleh operator.")
        if on_step is not None:
            await on_step(step)
        step_prompt = (f"{memory_block}\n\n" if memory_block else "") + (
            f"<original_task>\n{req.task}\n</original_task>\n"
            f"<plan_step index=\"{step.index + 1}\" total=\"{len(steps)}\">\n{step.prompt}\n</plan_step>\n"
            "Kerjakan langkah ini saja secara ringkas dan padat."
        )
        agent = _make_agent(model, system_prompt, mcp, extra_servers)
        result = None
        for attempt in (1, 2):
            try:
                if mcp:
                    async with agent:
                        result = await asyncio.wait_for(
                            agent.run(step_prompt, usage_limits=limits, model_settings=settings),
                            timeout=AGENT_RUN_TIMEOUT,
                        )
                else:
                    result = await asyncio.wait_for(
                        agent.run(step_prompt, usage_limits=limits, model_settings=settings),
                        timeout=AGENT_RUN_TIMEOUT,
                    )
                break
            except GatewayModelError:
                if attempt == 1:
                    recovered = True  # recovery: coba ulang sekali
                    continue
                raise
        if result is None:
            raise GatewayModelError("Langkah tidak menghasilkan output.")

        text = str(result.output)
        if SELF_CHECK_ENABLED:
            score, issues = assess_output_quality(text)
            if score < QUALITY_MIN_SCORE:
                corrective = step_prompt + (
                    f"\nCatatan: jawaban sebelumnya bermasalah ({'; '.join(issues)}). "
                    "Perbaiki dan jawab ulang langkah ini secara lengkap."
                )
                try:
                    retry_agent = _make_agent(model, system_prompt, mcp, extra_servers)
                    if mcp:
                        async with retry_agent:
                            r2 = await asyncio.wait_for(
                                retry_agent.run(corrective, usage_limits=limits, model_settings=settings),
                                timeout=AGENT_RUN_TIMEOUT,
                            )
                    else:
                        r2 = await asyncio.wait_for(
                            retry_agent.run(corrective, usage_limits=limits, model_settings=settings),
                            timeout=AGENT_RUN_TIMEOUT,
                        )
                    text2 = str(r2.output)
                    s2, _ = assess_output_quality(text2)
                    if s2 > score:
                        text = text2
                        result = r2
                        recovered = True
                except Exception as e:
                    logger.warning("Self-check retry gagal: %s", e)
        texts.append(text)
        s_in, s_out, s_tot, s_reason = _extract_usage(result.usage())
        tot_in += s_in
        tot_out += s_out
        tot_tok += s_tot
        tot_reason += s_reason
        all_tool_calls.extend(_extract_tool_calls(result.all_messages()))

    return {
        "final_text": "\n\n".join(texts),
        "model_name": model_name,
        "in_tok": tot_in,
        "out_tok": tot_out,
        "tot_tok": tot_tok,
        "reasoning_tok": tot_reason,
        "tool_calls": all_tool_calls,
        "recovered": recovered,
        "step_count": len(steps),
    }


async def _enforce_quota(actor: AuthenticatedActor) -> dict:
    status = await billing.check_quota(actor.user_id, actor.role)
    if not status["ok"]:
        raise HTTPException(
            status_code=402,
            detail=(
                "Kuota billing bulanan terlampaui "
                f"(tokens {status['used_tokens']}/{status['token_quota'] or 'unlimited'}, "
                f"cost ${status['used_cost']}/${status['cost_quota'] or 'unlimited'})."
            ),
        )
    return status


async def _resolve_compat_model(actor: AuthenticatedActor, model_spec: str):
    """Pilih model: BYOK user bila prefix cocok, jika tidak platform."""
    requested = llm_registry.split_spec(model_spec)[1] if model_spec else FAST_CHAIN[0]
    byok = await billing.resolve_byok(actor.user_id, requested)
    if byok and byok.get("api_key"):
        try:
            registry = LLMRegistry([
                ProviderSpec(
                    name=byok["provider"], kind=byok.get("kind", "openai"),
                    base_url=byok.get("base_url", ""), api_key=byok["api_key"],
                )
            ])
            model = registry.build(f"{byok['provider']}:{requested}")
            return model, requested, "byok", byok["provider"]
        except Exception as e:
            logger.warning("BYOK build gagal, fallback platform: %s", e)
    model = llm_registry.build(model_spec) if model_spec else fast_model
    provider = llm_registry.split_spec(model_spec)[0] if model_spec else llm_registry.default_name
    return model, requested, "platform", provider


async def _lookup_limits(owner_id: str) -> tuple[str, int, int]:
    if not db_pool:
        return "viewer", DEFAULT_ROLE_LIMITS["viewer"][0], DEFAULT_ROLE_LIMITS["viewer"][1]
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT role, rpm_limit, daily_token_budget FROM gateway_users WHERE user_id=$1", owner_id
        )
    if not row:
        return "viewer", DEFAULT_ROLE_LIMITS["viewer"][0], DEFAULT_ROLE_LIMITS["viewer"][1]
    return row["role"], int(row["rpm_limit"]), int(row["daily_token_budget"])


def _actor_for_task(owner_id: str, role: str, rpm: int, budget: int) -> AuthenticatedActor:
    policy = ROLE_POLICIES.get(role, ROLE_POLICIES["viewer"])
    return AuthenticatedActor(
        user_id=owner_id, display_name=owner_id, role=role, policy=policy,
        rpm_limit=rpm, daily_token_budget=budget, source="task",
    )


async def _run_workflow(actor: AuthenticatedActor, workflow: dict, model_spec: str = "fast") -> dict:
    model_spec = _resolve_model_spec(model_spec)
    outputs: list[dict] = []
    context = ""
    for step in workflow.get("steps", []):
        prompt = str(step.get("prompt") or "")
        if context:
            prompt += f"\n\n<previous_outputs>\n{context[-3000:]}\n</previous_outputs>"
        res = await _compat_generate(
            actor, model_spec=model_spec,
            system_prompt=f"Anda mengeksekusi workflow '{workflow.get('name','workflow')}' step '{step.get('id')}'.",
            task=prompt, history_turns=[], max_tokens=int(step.get("max_tokens", 800)),
            session_id=f"wf-{workflow.get('id','')}", domain=str(step.get("domain") or "code"),
        )
        outputs.append({"id": step.get("id"), "output": res["content"], "model": res["model"], "tokens": res["tot_tok"]})
        context += f"\n[{step.get('id')}]\n{res['content']}"
    return {"workflow_id": workflow.get("id"), "name": workflow.get("name"),
            "steps": outputs, "total_tokens": sum(o["tokens"] for o in outputs)}


async def _run_benchmark(actor: AuthenticatedActor, benchmark: dict) -> dict:
    results: list[dict] = []
    for case in benchmark.get("cases", []):
        try:
            res = await _compat_generate(
                actor, model_spec=_resolve_model_spec(str(case.get("model") or "fast")),
                system_prompt="", task=str(case.get("prompt") or ""), history_turns=[],
                max_tokens=int(case.get("max_tokens", 256)),
                session_id=f"bm-{benchmark.get('id','')}", domain="code",
            )
            ok, missing = match_expected(res["content"], case.get("expect", []))
            results.append({"name": case.get("name"), "ok": ok, "missing": missing, "output": res["content"][:400]})
        except Exception as e:
            results.append({"name": case.get("name"), "ok": False, "error": str(e)[:200]})
    return {"results": results, **score_results(results)}


async def _index_files(actor: AuthenticatedActor, files: list[dict]) -> dict:
    indexed = 0
    chunks_total = 0
    for item in files[:200]:
        path = str(item.get("path") or "").strip()
        content = str(item.get("content") or "")
        if not path or not content.strip():
            continue
        chunks = chunk_text(content, 800, 100)[:20]
        if not chunks:
            continue
        vectors = await embed_texts(MCP_BASE_URL, MCP_AUTH_TOKEN, chunks)
        if len(vectors) != len(chunks):
            continue
        payload = [
            (idx, chunk, "[" + ",".join(f"{v:.6f}" for v in vectors[idx]) + "]")
            for idx, chunk in enumerate(chunks)
        ]
        await workbench.replace_file_index(actor.user_id, path, payload)
        indexed += 1
        chunks_total += len(payload)
    return {"files_indexed": indexed, "chunks": chunks_total}


async def _background_worker() -> None:
    while True:
        try:
            task = await workbench.claim_next_task()
            if not task:
                await asyncio.sleep(2)
                continue
            role, rpm, budget = await _lookup_limits(task["owner_id"])
            actor = _actor_for_task(task["owner_id"], role, rpm, budget)
            payload = task.get("payload") or {}
            try:
                if task["kind"] == "workflow":
                    wf = await workbench.get_workflow(task["owner_id"], str(payload.get("workflow_id") or ""))
                    if not wf:
                        raise ValueError("Workflow tidak ditemukan.")
                    result = await _run_workflow(actor, wf, str(payload.get("model") or "fast"))
                elif task["kind"] == "benchmark":
                    bm = await workbench.get_benchmark(task["owner_id"], str(payload.get("benchmark_id") or ""))
                    if not bm:
                        raise ValueError("Benchmark tidak ditemukan.")
                    run = await _run_benchmark(actor, bm)
                    saved = await workbench.save_benchmark_run(task["owner_id"], bm["id"], run["results"])
                    result = {"summary": saved, "results": run["results"]}
                elif task["kind"] == "index":
                    result = await _index_files(actor, list(payload.get("files") or []))
                else:
                    raise ValueError(f"kind tidak dikenal: {task['kind']}")
                await workbench.complete_task(task["task_id"], "done", result)
            except Exception as e:
                logger.warning("Background task %s gagal: %s", task.get("task_id"), e)
                await workbench.complete_task(task["task_id"], "failed", None, str(e)[:500])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Background worker error: %s", e)
            await asyncio.sleep(2)


async def _route_domain(
    task: str,
    allowed: frozenset[str],
    actor: Optional[AuthenticatedActor] = None,
    session_id: str = "",
) -> str:
    route_agent = _make_agent(
        router_model,
        f"Pilih tepat SATU kata domain dari daftar berikut: {', '.join(sorted(allowed))}. Jawab hanya 1 kata tersebut tanpa tanda baca.",
    )
    try:
        res = await route_agent.run(task[:600], model_settings={"max_tokens": 16})
        picked = re.sub(r"[^a-z]", "", str(res.output).lower())
        if picked in allowed:
            if actor is not None:
                r_in, r_out, r_tot, r_reason = _extract_usage(res.usage())
                await _log_llm_usage(
                    actor=actor,
                    stage="router",
                    domain=picked,
                    session_id=session_id,
                    model_used=_resolved_model_name(res, ROUTER_CHAIN[0]),
                    in_tok=r_in,
                    out_tok=r_out,
                    reasoning_tok=r_reason,
                    total_tok=r_tot,
                )
            return picked
    except Exception as e:
        logger.warning("Router model gagal, fallback ke domain default: %s", failure_from(e))
    return "code" if "code" in allowed else sorted(allowed)[0]


@asynccontextmanager
async def lifespan(app: FastAPI):
    global db_pool, redis_client, skills_cache
    skills_cache = _load_skills()
    if DATABASE_URL:
        db_pool = await asyncpg.create_pool(dsn=DATABASE_URL, min_size=1, max_size=6)
    redis_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    tenant_manager.bind(db_pool, redis_client)
    await tenant_manager.init_schema()
    await _init_gateway_tables()
    await mcp_registry.ensure_schema()
    await billing.ensure_schema()
    await workbench.ensure_schema()
    worker_task = asyncio.create_task(_background_worker())
    try:
        yield
    finally:
        worker_task.cancel()
        try:
            await worker_task
        except Exception:
            pass
        await close_http_clients()
        if db_pool:
            await db_pool.close()
        if redis_client:
            await redis_client.aclose()


app = FastAPI(title="Agent Platform Gateway", version=APP_VERSION, lifespan=lifespan)
app.include_router(tenant_manager.build_router())
app.include_router(build_rag_router(tenant_manager, lambda: db_pool, MCP_BASE_URL, MCP_AUTH_TOKEN))


RAW_CRED_LEAK_RE = re.compile(
    r"(?i)(?:^|\s)(?:authorization\s*:\s*bearer\s+\S{10,}|cookie\s*:\s*[^\s;]{2,}=[^\s;]{6,}|set-cookie\s*:)\S*|eyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}"
)


def _enforce_inbound_credential_guard(domain: str, mode: str, task: str, context_data: str) -> None:
    """Blokir kredensial mentah yang tidak sengaja ditempel di prompt/konteks agar tidak bocor ke LLM eksternal."""
    if domain != "devsecops" and mode != "offensive":
        return
    combined = f"{task}\n{context_data}"
    if RAW_CRED_LEAK_RE.search(combined):
        raise HTTPException(
            status_code=400,
            detail=(
                "AUTH_GUARD: Terdeteksi Authorization/Cookie/JWT mentah di teks prompt atau Konteks. "
                "Demi keamanan (agar kredensial tidak terkirim ke provider LLM & tidak tersimpan di riwayat chat), "
                "hapus dari teks dan masukkan melalui panel '+ Auth Guard'."
            ),
        )


def _extract_web_target_url(task: str, context_data: str, history: list[ModelMessage]) -> Optional[str]:
    combined = f"{task}\n{context_data}"
    for m in PUBLIC_WEB_URL_RE.finditer(combined):
        u = m.group(0).rstrip(".,)")
        if "github.com/" not in u:
            return u
    kind, prev_url = _extract_last_target(history)
    if kind == "web" and prev_url:
        return prev_url
    return None


async def _mint_ephemeral_auth(
    actor: AuthenticatedActor,
    req: "AgentRunRequest",
    target_url: Optional[str],
) -> Optional[dict[str, Any]]:
    has_header = bool(req.auth_header.strip())
    has_login = bool(req.login_url.strip() and req.login_payload.strip())
    if not has_header and not has_login:
        return None

    if not MCP_AUTH_TOKEN:
        raise HTTPException(status_code=503, detail="MCP_AUTH_TOKEN belum dikonfigurasi (fail-closed).")
    headers = {"Authorization": f"Bearer {MCP_AUTH_TOKEN}"}
    if actor.user_id:
        headers["X-Actor-Id"] = actor.user_id
    headers["X-Role"] = actor.role
    async with httpx.AsyncClient(timeout=18.0) as client:
        if has_header:
            if not target_url:
                raise HTTPException(status_code=400, detail="AUTH_GUARD: Sertakan URL target publik di instruksi agar Auth Guard dapat mengunci origin.")
            resp = await client.post(
                f"{MCP_BASE_URL}/internal/ephemeral-auth",
                headers=headers,
                json={"owner_id": actor.user_id, "target_url": target_url, "auth_header": req.auth_header, "ttl_sec": 180},
            )
        else:
            resp = await client.post(
                f"{MCP_BASE_URL}/internal/ephemeral-login",
                headers=headers,
                json={
                    "owner_id": actor.user_id,
                    "login_url": req.login_url.strip(),
                    "payload_json": req.login_payload.strip(),
                    "target_url": target_url or req.login_url.strip(),
                    "ttl_sec": 180,
                },
            )
    if resp.status_code != 200:
        detail = resp.text[:240]
        try:
            detail = resp.json().get("detail", detail)
        except Exception:
            pass
        raise HTTPException(status_code=400, detail=str(detail))
    return resp.json()


async def _revoke_ephemeral_auth(auth_ref: Optional[str], owner_id: str = "") -> None:
    if not auth_ref:
        return
    headers = {"Authorization": f"Bearer {MCP_AUTH_TOKEN}"} if MCP_AUTH_TOKEN else {}
    if owner_id:
        headers["X-Actor-Id"] = owner_id
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.delete(f"{MCP_BASE_URL}/internal/ephemeral-auth/{auth_ref}", headers=headers)
    except Exception:
        pass


class AgentRunRequest(BaseModel):
    domain: Optional[DomainType] = None
    mode: ModeType = "auto"
    use_tools: bool = False
    task: str = Field(..., min_length=1, max_length=20000)
    session_id: str = Field(default="default", max_length=80)
    context_data: str = Field(default="", max_length=30000)
    auth_header: str = Field(default="", max_length=4000)
    login_url: str = Field(default="", max_length=500)
    login_payload: str = Field(default="", max_length=2000)
    approval_id: str = Field(default="", max_length=80)
    mcp_servers: list[str] = Field(default_factory=list)


class ChatMessage(BaseModel):
    role: str = "user"
    content: Any = ""


class ChatCompletionRequest(BaseModel):
    model: Optional[str] = None
    messages: list[ChatMessage] = Field(default_factory=list)
    stream: bool = False
    max_tokens: Optional[int] = Field(default=None, ge=1, le=32000)
    temperature: Optional[float] = None
    user: Optional[str] = None


class ResponsesRequest(BaseModel):
    model: Optional[str] = None
    input: Any = ""
    stream: bool = False
    max_output_tokens: Optional[int] = Field(default=None, ge=1, le=32000)
    instructions: Optional[str] = None


class ApprovalCreateRequest(BaseModel):
    domain: Optional[str] = None
    mode: str = "offensive"
    target: str = Field(default="", max_length=500)
    reason: str = Field(default="", max_length=500)


class MCPServerUpsert(BaseModel):
    server_id: Optional[str] = None
    name: str = Field(..., min_length=1, max_length=120)
    transport: str = "http"
    endpoint: str = Field(..., min_length=1, max_length=800)
    args: list[str] = Field(default_factory=list)
    headers: Optional[dict[str, str]] = None
    env: Optional[dict[str, str]] = None
    allowed_roles: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    enabled: bool = True


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "version": APP_VERSION,
        "domains_loaded": sorted(skills_cache.keys()),
        "rbac_roles": list(ROLE_POLICIES.keys()),
        "multi_tenant": True,
        "streaming_ready": True,
        "model_chains": {
            "router": ROUTER_CHAIN,
            "worker": WORKER_CHAIN,
            "fast": FAST_CHAIN,
            "code": CODE_CHAIN,
            "offensive": OFFENSIVE_CHAIN,
        },
        "providers": llm_registry.health(),
        "audit_db_ready": db_pool is not None,
    }


async def _check_dependencies() -> dict[str, Any]:
    checks: dict[str, Any] = {}

    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await asyncio.wait_for(conn.fetchval("SELECT 1"), timeout=2.0)
            checks["database"] = {"ok": True}
        except Exception as e:
            checks["database"] = {"ok": False, "error": str(e)[:160]}
    else:
        checks["database"] = {"ok": False, "error": "pool tidak terinisialisasi"}

    if redis_client:
        try:
            await asyncio.wait_for(redis_client.ping(), timeout=2.0)
            checks["redis"] = {"ok": True}
        except Exception as e:
            checks["redis"] = {"ok": False, "error": str(e)[:160]}
    else:
        checks["redis"] = {"ok": False, "error": "client tidak terinisialisasi"}

    if MCP_AUTH_TOKEN:
        try:
            headers = {"Authorization": f"Bearer {MCP_AUTH_TOKEN}"}
            async with httpx.AsyncClient(timeout=httpx.Timeout(2.0)) as client:
                r = await client.get(f"{MCP_BASE_URL}/health", headers=headers)
            checks["mcp_hub"] = {"ok": r.status_code == 200, "status": r.status_code}
        except Exception as e:
            checks["mcp_hub"] = {"ok": False, "error": str(e)[:160]}
    else:
        checks["mcp_hub"] = {"ok": False, "error": "MCP_AUTH_TOKEN kosong (fail-closed)"}

    provider = llm_registry.health()
    checks["llm_provider"] = {
        "ok": bool(provider.get("ready")),
        "providers": len(provider.get("providers", [])),
    }
    return checks


@app.get("/ready")
async def ready():
    """Readiness gate: 200 hanya bila seluruh dependensi inti siap."""
    checks = await _check_dependencies()
    ok = all(bool(c.get("ok")) for c in checks.values())
    return JSONResponse(
        {"ready": ok, "version": APP_VERSION, "checks": checks},
        status_code=200 if ok else 503,
    )


# ---- VS Code / [OI] compatibility API (Phase 5) ----

class RunCancelled(RuntimeError):
    """Run dibatalkan oleh operator via /v1/agent/runs/{id}/cancel."""


def _api_key_from(request: Request, x_api_key: Optional[str]) -> Optional[str]:
    return compat.extract_api_key(request.headers.get("authorization"), x_api_key)


def _model_catalog_entries() -> list[tuple[str, str]]:
    seen: dict[str, str] = {}
    for chain in (ROUTER_CHAIN, WORKER_CHAIN, FAST_CHAIN, CODE_CHAIN, OFFENSIVE_CHAIN):
        for spec in chain:
            provider, model = llm_registry.split_spec(spec)
            if model and model not in seen:
                seen[model] = provider
    for name in llm_registry.providers:
        seen.setdefault(name, name)
    return sorted(seen.items())


def _resolve_model_spec(requested: Optional[str]) -> str:
    req = (requested or "").strip()
    if not req:
        return FAST_CHAIN[0]
    aliases = {
        "router": ROUTER_CHAIN[0], "worker": WORKER_CHAIN[0],
        "fast": FAST_CHAIN[0], "code": CODE_CHAIN[0], "offensive": OFFENSIVE_CHAIN[0],
    }
    if req.lower() in aliases:
        return aliases[req.lower()]
    for chain in (ROUTER_CHAIN, WORKER_CHAIN, FAST_CHAIN, CODE_CHAIN, OFFENSIVE_CHAIN):
        for spec in chain:
            if llm_registry.split_spec(spec)[1] == req:
                return spec
    return req  # fallback: dibangun via provider default


def _history_messages(history_turns: list[tuple[str, str]]) -> list[ModelMessage]:
    msgs: list[ModelMessage] = []
    for role, content in history_turns or []:
        if not content:
            continue
        if role == "user":
            msgs.append(ModelRequest(parts=[UserPromptPart(content=content[:4000])]))
        else:
            msgs.append(ModelResponse(parts=[TextPart(content=content[:8000])]))
    return msgs


async def _is_cancelled(run_id: Optional[str]) -> bool:
    if not run_id or not redis_client:
        return False
    try:
        return bool(await redis_client.get(f"cancel:run:{run_id}"))
    except Exception:
        return False


async def _approval_ok(actor: AuthenticatedActor, approval_id: str, mode: str) -> bool:
    if not APPROVAL_REQUIRED_OFFENSIVE or mode != "offensive":
        return True
    if not approval_id or not db_pool:
        return False
    try:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT actor_id, status, mode, expires_at FROM agent_approvals WHERE approval_id=$1",
                approval_id,
            )
    except Exception:
        return False
    if not row:
        return False
    if row["actor_id"] != actor.user_id or row["status"] != "approved" or row["mode"] != mode:
        return False
    return row["expires_at"] > datetime.now(timezone.utc)


async def _compat_generate(
    actor: AuthenticatedActor,
    *,
    model_spec: str,
    system_prompt: str,
    task: str,
    history_turns: list[tuple[str, str]],
    max_tokens: int,
    session_id: str,
    domain: str = "code",
) -> dict[str, Any]:
    """Eksekusi single-shot untuk endpoint [OI]-compatible (chat/responses)."""
    started = time.perf_counter()
    reserved = await tenant_manager.reserve_tokens(actor, max_tokens)
    model, requested, billing_mode, provider = await _resolve_compat_model(actor, model_spec)
    prompt = (system_prompt or "Anda adalah asisten yang ringkas dan akurat.").rstrip() + STATIC_SECURITY_FOOTER
    agent = _make_agent(model, prompt)
    hist = _history_messages(history_turns)
    try:
        result = await asyncio.wait_for(
            agent.run(task, message_history=hist, model_settings={"max_tokens": max_tokens}),
            timeout=AGENT_RUN_TIMEOUT,
        )
    except asyncio.TimeoutError:
        await tenant_manager.settle_tokens(actor, reserved, None)
        raise HTTPException(status_code=504, detail="Batas waktu eksekusi tercapai.")
    except GatewayModelError as e:
        await tenant_manager.settle_tokens(actor, reserved, None)
        raise HTTPException(status_code=502, detail=str(e))
    content = str(result.output)
    in_tok, out_tok, tot_tok, reasoning_tok = _extract_usage(result.usage())
    used_model = _resolved_model_name(result, requested)
    latency_ms = int((time.perf_counter() - started) * 1000)
    cost_usd, attempt, used_fallback = _cost_and_fallback(used_model, [model_spec], in_tok, out_tok)
    budget = await tenant_manager.settle_tokens(actor, reserved, tot_tok)
    await _log_llm_usage(
        actor=actor, stage="compat", domain=domain, session_id=session_id,
        model_used=used_model, in_tok=in_tok, out_tok=out_tok,
        reasoning_tok=reasoning_tok, total_tok=tot_tok,
        cost_usd=cost_usd, attempt=attempt, fallback_used=used_fallback,
        billing_mode=billing_mode, provider=provider,
    )
    await _log_audit(
        actor=actor, session_id=session_id, domain=domain, execution_path="compat",
        model_used=used_model, task=task, status="ok", http_status=200,
        latency_ms=latency_ms, in_tok=in_tok, out_tok=out_tok, total_tok=tot_tok,
        cost_usd=cost_usd,
    )
    return {
        "content": content, "model": used_model,
        "in_tok": in_tok, "out_tok": out_tok, "tot_tok": tot_tok,
        "budget": budget, "latency_ms": latency_ms,
    }


def _sse_data(obj: Any) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def _sse_event(name: str, obj: Any) -> str:
    return f"event: {name}\ndata: {json.dumps(obj, ensure_ascii=False)}\n\n"


async def _chat_stream_gen(
    actor: AuthenticatedActor,
    *,
    model_spec: str,
    system_prompt: str,
    task: str,
    history_turns: list[tuple[str, str]],
    max_tokens: int,
    session_id: str,
    cid: str,
):
    reserved = 0
    requested = llm_registry.split_spec(model_spec)[1] if model_spec else FAST_CHAIN[0]
    used_model = requested
    try:
        reserved = await tenant_manager.reserve_tokens(actor, max_tokens)
        model, requested, billing_mode, provider = await _resolve_compat_model(actor, model_spec)
        prompt = (system_prompt or "Anda adalah asisten yang ringkas dan akurat.").rstrip() + STATIC_SECURITY_FOOTER
        agent = _make_agent(model, prompt)
        hist = _history_messages(history_turns)
        chunks: list[str] = []
        in_tok = out_tok = tot_tok = reasoning_tok = 0
        async with agent.run_stream(task, message_history=hist, model_settings={"max_tokens": max_tokens}) as stream:
            async for delta in stream.stream_text(delta=True):
                if delta:
                    chunks.append(delta)
                    yield _sse_data(compat.chat_stream_chunk(cid, requested, delta))
            in_tok, out_tok, tot_tok, reasoning_tok = _extract_usage(stream.usage())
            used_model = _resolved_model_name(stream, requested)
        budget = await tenant_manager.settle_tokens(actor, reserved, tot_tok)
        await _log_llm_usage(
            actor=actor, stage="compat_stream", domain="code", session_id=session_id,
            model_used=used_model, in_tok=in_tok, out_tok=out_tok,
            reasoning_tok=reasoning_tok, total_tok=tot_tok,
            billing_mode=billing_mode, provider=provider,
        )
        await _log_audit(
            actor=actor, session_id=session_id, domain="code", execution_path="compat_stream",
            model_used=used_model, task=task, status="ok", http_status=200,
            latency_ms=0, in_tok=in_tok, out_tok=out_tok, total_tok=tot_tok,
        )
        yield _sse_data(compat.chat_stream_chunk(cid, used_model, "", "stop"))
        yield _sse_data({"budget": budget})
        yield "data: [DONE]\n\n"
    except Exception as e:
        await tenant_manager.settle_tokens(actor, reserved, None)
        yield _sse_data({"error": {"message": str(e)[:400], "type": "gateway_error"}})
        yield "data: [DONE]\n\n"


async def _responses_stream_gen(
    actor: AuthenticatedActor,
    *,
    model_spec: str,
    system_prompt: str,
    task: str,
    history_turns: list[tuple[str, str]],
    max_tokens: int,
    session_id: str,
    cid: str,
):
    requested = llm_registry.split_spec(model_spec)[1] if model_spec else FAST_CHAIN[0]
    used_model = requested
    reserved = 0
    try:
        reserved = await tenant_manager.reserve_tokens(actor, max_tokens)
        model, requested, billing_mode, provider = await _resolve_compat_model(actor, model_spec)
        prompt = (system_prompt or "Anda adalah asisten yang ringkas dan akurat.").rstrip() + STATIC_SECURITY_FOOTER
        agent = _make_agent(model, prompt)
        hist = _history_messages(history_turns)
        chunks: list[str] = []
        in_tok = out_tok = tot_tok = reasoning_tok = 0
        async with agent.run_stream(task, message_history=hist, model_settings={"max_tokens": max_tokens}) as stream:
            async for delta in stream.stream_text(delta=True):
                if delta:
                    chunks.append(delta)
                    ev = compat.responses_delta_event(cid, delta)
                    yield _sse_event(ev["type"], ev)
            in_tok, out_tok, tot_tok, reasoning_tok = _extract_usage(stream.usage())
            used_model = _resolved_model_name(stream, requested)
        await tenant_manager.settle_tokens(actor, reserved, tot_tok)
        await _log_llm_usage(
            actor=actor, stage="compat_stream", domain="code", session_id=session_id,
            model_used=used_model, in_tok=in_tok, out_tok=out_tok,
            reasoning_tok=reasoning_tok, total_tok=tot_tok,
            billing_mode=billing_mode, provider=provider,
        )
        ev = compat.responses_completed_event(cid, used_model, "".join(chunks))
        yield _sse_event(ev["type"], ev)
    except Exception as e:
        await tenant_manager.settle_tokens(actor, reserved, None)
        yield _sse_event("error", {"type": "error", "message": str(e)[:400]})


@app.get("/v1/models")
@app.get("/models")
async def list_models(request: Request, x_api_key: Optional[str] = Header(default=None)):
    await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return compat.model_catalog_payload(_model_catalog_entries())


@app.get("/v1/models/{model_id}")
async def get_model(model_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    entries = dict(_model_catalog_entries())
    if model_id not in entries:
        raise HTTPException(status_code=404, detail=f"Model '{model_id}' tidak ditemukan.")
    return {"id": model_id, "object": "model", "created": int(time.time()), "owned_by": entries[model_id]}


@app.post("/v1/chat/completions")
async def chat_completions(
    req: ChatCompletionRequest,
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    await tenant_manager.enforce_rate_and_budget(actor)
    await _enforce_quota(actor)
    if not req.messages:
        raise HTTPException(status_code=400, detail="messages wajib diisi.")
    system_prompt, task, history = compat.build_task([m.model_dump() for m in req.messages])
    if not task.strip():
        raise HTTPException(status_code=400, detail="Pesan user terakhir kosong.")
    spec = _resolve_model_spec(req.model)
    max_tokens = req.max_tokens or 1024
    cid = f"chatcmpl_{secrets.token_hex(8)}"
    session_id = f"compat-{actor.user_id}"
    if req.stream:
        return StreamingResponse(
            _chat_stream_gen(
                actor, model_spec=spec, system_prompt=system_prompt, task=task,
                history_turns=history, max_tokens=max_tokens, session_id=session_id, cid=cid,
            ),
            media_type="text/event-stream",
        )
    res = await _compat_generate(
        actor, model_spec=spec, system_prompt=system_prompt, task=task,
        history_turns=history, max_tokens=max_tokens, session_id=session_id,
    )
    return compat.chat_completion_payload(
        cid, res["model"], res["content"], res["in_tok"], res["out_tok"], res["tot_tok"]
    )


@app.post("/v1/responses")
async def responses_api(
    req: ResponsesRequest,
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    await tenant_manager.enforce_rate_and_budget(actor)
    await _enforce_quota(actor)
    task = compat.responses_input_to_text(req.input)
    if not task.strip():
        raise HTTPException(status_code=400, detail="input tidak boleh kosong.")
    spec = _resolve_model_spec(req.model)
    max_tokens = req.max_output_tokens or 1024
    cid = f"resp_{secrets.token_hex(8)}"
    session_id = f"compat-{actor.user_id}"
    system_prompt = (req.instructions or "").strip()
    if req.stream:
        return StreamingResponse(
            _responses_stream_gen(
                actor, model_spec=spec, system_prompt=system_prompt, task=task,
                history_turns=[], max_tokens=max_tokens, session_id=session_id, cid=cid,
            ),
            media_type="text/event-stream",
        )
    res = await _compat_generate(
        actor, model_spec=spec, system_prompt=system_prompt, task=task,
        history_turns=[], max_tokens=max_tokens, session_id=session_id,
    )
    usage = {"input_tokens": res["in_tok"], "output_tokens": res["out_tok"], "total_tokens": res["tot_tok"]}
    return compat.responses_payload(cid, res["model"], res["content"], usage)


@app.get("/v1/agent/runs")
async def list_runs(request: Request, limit: int = 20, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not db_pool:
        return {"runs": []}
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT run_id, session_id, domain, mode, plan, state, error_detail, started_at, updated_at
            FROM agent_runs WHERE actor_id = $1 ORDER BY started_at DESC LIMIT $2
            """,
            actor.user_id, max(1, min(int(limit), 100)),
        )
    return {
        "runs": [
            {
                "run_id": r["run_id"], "session_id": r["session_id"], "domain": r["domain"],
                "mode": r["mode"], "plan": r["plan"], "state": r["state"], "error_detail": r["error_detail"],
                "started_at": r["started_at"].isoformat() if r["started_at"] else None,
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            }
            for r in rows
        ]
    }


@app.get("/v1/agent/runs/{run_id}")
async def get_run(run_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not db_pool:
        raise HTTPException(status_code=404, detail="Run tidak ditemukan.")
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM agent_runs WHERE run_id = $1", run_id)
    if not row:
        raise HTTPException(status_code=404, detail="Run tidak ditemukan.")
    if row["actor_id"] != actor.user_id and actor.role != "admin":
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses run user lain.")
    return {
        "run_id": row["run_id"], "actor_id": row["actor_id"], "session_id": row["session_id"],
        "domain": row["domain"], "mode": row["mode"], "plan": row["plan"], "state": row["state"],
        "error_detail": row["error_detail"],
        "started_at": row["started_at"].isoformat() if row["started_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


@app.post("/v1/agent/runs/{run_id}/cancel")
async def cancel_run(run_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if db_pool:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT actor_id FROM agent_runs WHERE run_id = $1", run_id)
            if row and row["actor_id"] != actor.user_id and actor.role != "admin":
                raise HTTPException(status_code=403, detail="Tidak diizinkan membatalkan run user lain.")
    if redis_client:
        try:
            await redis_client.set(f"cancel:run:{run_id}", "1", ex=300)
        except Exception:
            pass
    return {"cancelled": True, "run_id": run_id}


@app.post("/v1/approvals")
async def create_approval(req: ApprovalCreateRequest, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database belum siap.")
    aid = f"apr_{secrets.token_hex(8)}"
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO agent_approvals (approval_id, actor_id, domain, mode, target, reason, status, expires_at)
            VALUES ($1,$2,$3,$4,$5,$6,'pending', NOW() + make_interval(secs => 300))
            """,
            aid, actor.user_id, (req.domain or "").strip().lower(), req.mode, req.target.strip(), req.reason.strip(),
        )
    return {"approval_id": aid, "status": "pending", "expires_in": 300, "mode": req.mode, "domain": req.domain, "target": req.target}


@app.get("/v1/approvals")
async def list_approvals(request: Request, status: Optional[str] = None, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not db_pool:
        return {"approvals": []}
    query = "SELECT approval_id, actor_id, domain, mode, target, reason, status, created_at, expires_at, decided_at FROM agent_approvals"
    params: list = []
    if actor.role != "admin":
        query += " WHERE actor_id = $1"
        params.append(actor.user_id)
        if status:
            query += " AND status = $2"
            params.append(status)
    elif status:
        query += " WHERE status = $1"
        params.append(status)
    query += " ORDER BY created_at DESC LIMIT 100"
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(query, *params)
    return {
        "approvals": [
            {
                "approval_id": r["approval_id"], "actor_id": r["actor_id"], "domain": r["domain"],
                "mode": r["mode"], "target": r["target"], "reason": r["reason"], "status": r["status"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "expires_at": r["expires_at"].isoformat() if r["expires_at"] else None,
                "decided_at": r["decided_at"].isoformat() if r["decided_at"] else None,
            }
            for r in rows
        ]
    }


async def _decide_approval(approval_id: str, actor: AuthenticatedActor, decision: str) -> dict:
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database belum siap.")
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT actor_id, status, expires_at FROM agent_approvals WHERE approval_id = $1", approval_id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Approval tidak ditemukan.")
        if row["actor_id"] != actor.user_id and actor.role != "admin":
            raise HTTPException(status_code=403, detail="Tidak diizinkan memutuskan approval user lain.")
        if row["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"Approval sudah {row['status']}.")
        if row["expires_at"] and row["expires_at"] <= datetime.now(timezone.utc):
            raise HTTPException(status_code=410, detail="Approval sudah kedaluwarsa.")
        await conn.execute(
            "UPDATE agent_approvals SET status=$1, decided_at=NOW() WHERE approval_id=$2",
            decision, approval_id,
        )
    return {"approval_id": approval_id, "status": decision}


@app.post("/v1/approvals/{approval_id}/approve")
async def approve(approval_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return await _decide_approval(approval_id, actor, "approved")


@app.post("/v1/approvals/{approval_id}/deny")
async def deny(approval_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return await _decide_approval(approval_id, actor, "denied")


@app.get("/v1/usage")
async def usage_api(request: Request, hours: int = 24, user_id: Optional[str] = None, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    target = (user_id or actor.user_id).strip().lower()
    if target != actor.user_id and actor.role != "admin":
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat melihat usage user lain.")
    window = max(1, min(int(hours), 720))
    if not db_pool:
        return {
            **compat.usage_payload(input_tokens=0, output_tokens=0, total_tokens=0, requests=0, cache_hits=0, cost_usd=0.0),
            "user_id": target, "window_hours": window, "budget": {},
        }
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT COALESCE(SUM(input_tokens),0) AS i, COALESCE(SUM(output_tokens),0) AS o,
                   COALESCE(SUM(total_tokens),0) AS t, COUNT(*) AS req, COALESCE(SUM(cost_usd),0) AS cost
            FROM llm_usage_events
            WHERE actor_id = $1 AND created_at >= NOW() - make_interval(hours => $2::int)
            """,
            target, window,
        )
        cache_hits = await conn.fetchval(
            "SELECT COUNT(*) FROM agent_audit_logs WHERE actor_id=$1 AND status='cache_hit' AND created_at >= NOW() - make_interval(hours => $2::int)",
            target, window,
        )
    budget = await tenant_manager.get_budget_status(actor) if target == actor.user_id else {}
    return {
        **compat.usage_payload(
            input_tokens=int(row["i"]), output_tokens=int(row["o"]), total_tokens=int(row["t"]),
            requests=int(row["req"]), cache_hits=int(cache_hits or 0), cost_usd=float(row["cost"]),
        ),
        "user_id": target, "window_hours": window, "budget": budget,
    }


# ---- MCP Hybrid Integration (Phase 8) ----

def _require_admin(actor: AuthenticatedActor) -> None:
    if actor.role != "admin":
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat mengelola MCP registry.")


@app.get("/v1/mcp/servers")
async def mcp_list_servers(request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return {"servers": await mcp_registry.list_servers(actor.role)}


@app.post("/v1/mcp/servers")
async def mcp_upsert_server(req: MCPServerUpsert, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    _require_admin(actor)
    try:
        server = await mcp_registry.upsert_server(
            server_id=req.server_id,
            name=req.name,
            transport=req.transport,
            endpoint=req.endpoint,
            args=req.args,
            headers=req.headers,
            env=req.env,
            allowed_roles=req.allowed_roles,
            allowed_tools=req.allowed_tools,
            enabled=req.enabled,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return server


@app.delete("/v1/mcp/servers/{server_id}")
async def mcp_delete_server(server_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    _require_admin(actor)
    try:
        deleted = await mcp_registry.delete_server(server_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not deleted:
        raise HTTPException(status_code=404, detail="Server tidak ditemukan.")
    return {"deleted": True, "server_id": server_id}


@app.post("/v1/mcp/servers/{server_id}/enable")
async def mcp_enable_server(server_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    _require_admin(actor)
    server = await mcp_registry.set_enabled(server_id, True)
    if not server:
        raise HTTPException(status_code=404, detail="Server tidak ditemukan.")
    return server


@app.post("/v1/mcp/servers/{server_id}/disable")
async def mcp_disable_server(server_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    _require_admin(actor)
    server = await mcp_registry.set_enabled(server_id, False)
    if not server:
        raise HTTPException(status_code=404, detail="Server tidak ditemukan.")
    return server


@app.post("/v1/mcp/servers/{server_id}/test")
async def mcp_test_server(server_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    server = await mcp_registry.get_server(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Server tidak ditemukan.")
    if not role_allowed(server, actor.role):
        raise HTTPException(status_code=403, detail="Role tidak diizinkan memakai server ini.")
    return await mcp_registry.discover(server, role=actor.role, actor_id=actor.user_id)


@app.get("/v1/mcp/servers/{server_id}/tools")
async def mcp_server_tools(server_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    server = await mcp_registry.get_server(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Server tidak ditemukan.")
    if not role_allowed(server, actor.role):
        raise HTTPException(status_code=403, detail="Role tidak diizinkan memakai server ini.")
    result = await mcp_registry.discover(server, role=actor.role, actor_id=actor.user_id)
    return {
        "server_id": result["server_id"],
        "server_name": result["server_name"],
        "status": result["status"],
        "duration_ms": result["duration_ms"],
        "error": result["error"],
        "tools": result["tools"],
    }


@app.get("/v1/mcp/tools")
async def mcp_all_tools(request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    tools = await mcp_registry.discover_all(role=actor.role, actor_id=actor.user_id)
    return {"count": len(tools), "tools": tools}


@app.get("/v1/mcp/events")
async def mcp_events(
    request: Request,
    limit: int = 50,
    server_id: Optional[str] = None,
    x_api_key: Optional[str] = Header(default=None),
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    events = await mcp_registry.recent_events(
        actor_id=actor.user_id, role=actor.role, limit=limit, server_id=server_id
    )
    return {"events": events}


async def _resolve_extra_servers(actor: AuthenticatedActor, server_ids: list[str]) -> list[Any]:
    """Validasi permission server lalu bangun client MCP (http/stdio) untuk run."""
    requested = list(server_ids or [])
    for sid in requested:
        server = await mcp_registry.get_server(sid)
        if not server:
            raise HTTPException(status_code=404, detail=f"MCP server '{sid}' tidak ditemukan.")
        if not server.get("enabled") or not role_allowed(server, actor.role):
            raise HTTPException(
                status_code=403,
                detail=f"MCP server '{sid}' tidak tersedia untuk role '{actor.role}'.",
            )
    return await mcp_registry.build_clients(requested, actor.role, actor.user_id)


# ---- Observability, Evaluation & Governance (Phase 9) ----

# ---- Billing & BYOK (Phase 11) ----

def _owner_scope(actor: AuthenticatedActor, user_id: Optional[str]) -> str:
    target = (user_id or actor.user_id).strip().lower()
    if target != actor.user_id and actor.role != "admin":
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat mengakses billing user lain.")
    return target


@app.get("/v1/billing/account")
async def billing_account(
    request: Request, user_id: Optional[str] = None, x_api_key: Optional[str] = Header(default=None)
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return await billing.get_account(_owner_scope(actor, user_id), actor.role if not user_id else "viewer")


@app.get("/v1/billing/quota")
async def billing_quota(
    request: Request, user_id: Optional[str] = None, x_api_key: Optional[str] = Header(default=None)
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    target = _owner_scope(actor, user_id)
    return await billing.check_quota(target, actor.role if not user_id else "viewer")


@app.get("/v1/billing/dashboard")
async def billing_dashboard(
    request: Request, days: int = 30, user_id: Optional[str] = None,
    x_api_key: Optional[str] = Header(default=None),
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return await billing.dashboard(_owner_scope(actor, user_id), days)


@app.get("/v1/billing/analytics")
async def billing_analytics(
    request: Request, days: int = 30, user_id: Optional[str] = None,
    x_api_key: Optional[str] = Header(default=None),
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return await billing.analytics(_owner_scope(actor, user_id), days)


@app.get("/v1/billing/ledger")
async def billing_ledger(
    request: Request, limit: int = 50, user_id: Optional[str] = None,
    x_api_key: Optional[str] = Header(default=None),
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return {"entries": await billing.ledger(_owner_scope(actor, user_id), limit)}


@app.post("/v1/billing/topup")
async def billing_topup(payload: dict = Body(...), x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    _require_admin(actor)
    owner = str(payload.get("owner_id") or actor.user_id).strip().lower()
    amount = float(payload.get("amount_usd") or 0)
    if amount == 0:
        raise HTTPException(status_code=400, detail="amount_usd tidak boleh 0.")
    return await billing.topup(owner, amount, str(payload.get("note") or ""))


@app.post("/v1/billing/plan")
async def billing_plan(payload: dict = Body(...), x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    _require_admin(actor)
    owner = str(payload.get("owner_id") or actor.user_id).strip().lower()
    plan = str(payload.get("plan") or "").strip()
    if plan not in PLAN_LIMITS:
        raise HTTPException(status_code=400, detail=f"plan harus salah satu: {', '.join(PLAN_LIMITS)}")
    token_quota = payload.get("monthly_token_quota")
    cost_quota = payload.get("monthly_cost_quota")
    return await billing.set_plan(
        owner, plan,
        int(token_quota) if token_quota is not None else None,
        float(cost_quota) if cost_quota is not None else None,
    )


@app.get("/v1/byok")
async def list_byok(request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return {"keys": await billing.list_byok(actor.user_id)}


@app.post("/v1/byok")
async def add_byok(payload: dict = Body(...), x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    try:
        entry = await billing.add_byok(
            actor.user_id,
            str(payload.get("provider") or ""),
            str(payload.get("kind") or "openai"),
            str(payload.get("base_url") or ""),
            str(payload.get("api_key") or ""),
            str(payload.get("model_prefix") or ""),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return entry


@app.delete("/v1/byok/{key_id}")
async def delete_byok(key_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not await billing.delete_byok(actor.user_id, key_id):
        raise HTTPException(status_code=404, detail="BYOK key tidak ditemukan.")
    return {"deleted": key_id}


# ---- Workflows & Benchmark Lab (Phase 12) ----

@app.get("/v1/workflows")
async def list_workflows(request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return {"workflows": await workbench.list_workflows(actor.user_id)}


@app.post("/v1/workflows")
async def create_workflow(payload: dict = Body(...), x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    definition = payload.get("definition") or {"steps": payload.get("steps") or []}
    try:
        return await workbench.create_workflow(actor.user_id, str(payload.get("name") or "Workflow"), definition)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/v1/workflows/{workflow_id}")
async def get_workflow(workflow_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    wf = await workbench.get_workflow(actor.user_id, workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow tidak ditemukan.")
    return wf


@app.delete("/v1/workflows/{workflow_id}")
async def delete_workflow(workflow_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not await workbench.delete_workflow(actor.user_id, workflow_id):
        raise HTTPException(status_code=404, detail="Workflow tidak ditemukan.")
    return {"deleted": workflow_id}


@app.post("/v1/workflows/{workflow_id}/run")
async def run_workflow(
    workflow_id: str, payload: dict = Body(default={}), x_api_key: Optional[str] = Header(default=None)
):
    actor = await tenant_manager.authenticate(x_api_key)
    wf = await workbench.get_workflow(actor.user_id, workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow tidak ditemukan.")
    if payload.get("background"):
        return await workbench.create_task(
            actor.user_id, "workflow", {"workflow_id": workflow_id, "model": str(payload.get("model") or "fast")}
        )
    await tenant_manager.enforce_rate_and_budget(actor)
    await _enforce_quota(actor)
    return await _run_workflow(actor, wf, str(payload.get("model") or "fast"))


@app.get("/v1/benchmarks")
async def list_benchmarks(request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return {"benchmarks": await workbench.list_benchmarks(actor.user_id)}


@app.post("/v1/benchmarks")
async def create_benchmark(payload: dict = Body(...), x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    try:
        return await workbench.create_benchmark(
            actor.user_id, str(payload.get("name") or "Benchmark"), list(payload.get("cases") or [])
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/v1/benchmarks/{benchmark_id}")
async def get_benchmark(benchmark_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    bm = await workbench.get_benchmark(actor.user_id, benchmark_id)
    if not bm:
        raise HTTPException(status_code=404, detail="Benchmark tidak ditemukan.")
    return bm


@app.delete("/v1/benchmarks/{benchmark_id}")
async def delete_benchmark(benchmark_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not await workbench.delete_benchmark(actor.user_id, benchmark_id):
        raise HTTPException(status_code=404, detail="Benchmark tidak ditemukan.")
    return {"deleted": benchmark_id}


@app.post("/v1/benchmarks/{benchmark_id}/run")
async def run_benchmark(
    benchmark_id: str, payload: dict = Body(default={}), x_api_key: Optional[str] = Header(default=None)
):
    actor = await tenant_manager.authenticate(x_api_key)
    bm = await workbench.get_benchmark(actor.user_id, benchmark_id)
    if not bm:
        raise HTTPException(status_code=404, detail="Benchmark tidak ditemukan.")
    if payload.get("background"):
        return await workbench.create_task(actor.user_id, "benchmark", {"benchmark_id": benchmark_id})
    await tenant_manager.enforce_rate_and_budget(actor)
    await _enforce_quota(actor)
    run = await _run_benchmark(actor, bm)
    saved = await workbench.save_benchmark_run(actor.user_id, benchmark_id, run["results"])
    return {"summary": saved, "results": run["results"]}


@app.get("/v1/benchmarks/{benchmark_id}/runs")
async def benchmark_runs(
    benchmark_id: str, request: Request, limit: int = 20, x_api_key: Optional[str] = Header(default=None)
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return {"runs": await workbench.list_benchmark_runs(actor.user_id, benchmark_id, limit)}


# ---- Project Indexing, Background Tasks, Workbench UI (Phase 12) ----

@app.post("/v1/project/index")
async def project_index(payload: dict = Body(...), x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    files = list(payload.get("files") or [])
    if not files:
        raise HTTPException(status_code=400, detail="files wajib berisi minimal satu {path, content}.")
    if payload.get("background"):
        return await workbench.create_task(actor.user_id, "index", {"files": files})
    return await _index_files(actor, files)


@app.get("/v1/project/stats")
async def project_stats(request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return await workbench.index_stats(actor.user_id)


@app.get("/v1/project/search")
async def project_search(
    request: Request, q: str = "", top_k: int = 8, x_api_key: Optional[str] = Header(default=None)
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not q.strip():
        raise HTTPException(status_code=400, detail="q wajib diisi.")
    try:
        vecs = await embed_texts(MCP_BASE_URL, MCP_AUTH_TOKEN, [q])
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Embedding gagal: {str(e)[:200]}")
    if not vecs:
        raise HTTPException(status_code=502, detail="Embedding kosong dari mcp-hub.")
    vec = "[" + ",".join(f"{v:.6f}" for v in vecs[0]) + "]"
    return {"query": q, "results": await workbench.search_index(actor.user_id, vec, top_k)}


@app.get("/v1/project/context")
async def project_context(
    request: Request, q: str = "", top_k: int = 6, x_api_key: Optional[str] = Header(default=None)
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not q.strip():
        raise HTTPException(status_code=400, detail="q wajib diisi.")
    vecs = await embed_texts(MCP_BASE_URL, MCP_AUTH_TOKEN, [q])
    if not vecs:
        raise HTTPException(status_code=502, detail="Embedding kosong dari mcp-hub.")
    vec = "[" + ",".join(f"{v:.6f}" for v in vecs[0]) + "]"
    hits = await workbench.search_index(actor.user_id, vec, top_k)
    block = "\n\n".join(
        f"[{h['path']}#{h['chunk_index']}]\n{h['content']}" for h in hits
    )
    return {
        "context": block[:6000],
        "sources": [{"path": h["path"], "chunk_index": h["chunk_index"], "distance": h["distance"]} for h in hits],
    }


@app.delete("/v1/project/index")
async def project_index_clear(request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return {"result": await workbench.clear_index(actor.user_id)}


@app.get("/v1/tasks")
async def list_tasks(request: Request, limit: int = 50, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    return {"tasks": await workbench.list_tasks(actor.user_id, limit)}


@app.post("/v1/tasks")
async def create_task(payload: dict = Body(...), x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    try:
        return await workbench.create_task(
            actor.user_id, str(payload.get("kind") or ""), dict(payload.get("payload") or {})
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/v1/tasks/{task_id}")
async def get_task(task_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    task = await workbench.get_task(actor.user_id, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task tidak ditemukan.")
    return task


@app.post("/v1/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    if not await workbench.cancel_task(actor.user_id, task_id):
        raise HTTPException(status_code=404, detail="Task tidak ditemukan atau sudah selesai.")
    return {"task_id": task_id, "state": "cancelled"}


@app.get("/workbench")
async def workbench_page():
    return PlainTextResponse(render_workbench_html(), media_type="text/html")


@app.get("/v1/metrics")
async def metrics(request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    _require_admin(actor)
    samples: list[tuple[str, dict[str, str], float]] = []
    if db_pool:
        async with db_pool.acquire() as conn:
            usage = await conn.fetchrow(
                """
                SELECT COUNT(*) AS req, COALESCE(SUM(input_tokens),0) AS i,
                       COALESCE(SUM(output_tokens),0) AS o, COALESCE(SUM(total_tokens),0) AS t,
                       COALESCE(SUM(cost_usd),0) AS c
                FROM llm_usage_events
                """
            )
            samples.extend([
                ("agentworkbench_llm_requests_total", {}, float(usage["req"])),
                ("agentworkbench_llm_tokens_total", {"type": "input"}, float(usage["i"])),
                ("agentworkbench_llm_tokens_total", {"type": "output"}, float(usage["o"])),
                ("agentworkbench_llm_tokens_total", {"type": "total"}, float(usage["t"])),
                ("agentworkbench_llm_cost_usd_total", {}, float(usage["c"])),
            ])
            for row in await conn.fetch("SELECT status, COUNT(*) AS n FROM agent_audit_logs GROUP BY status"):
                samples.append(("agentworkbench_audit_status_total", {"status": row["status"]}, float(row["n"])))
            for row in await conn.fetch("SELECT state, COUNT(*) AS n FROM agent_runs GROUP BY state"):
                samples.append(("agentworkbench_runs_state_total", {"state": row["state"]}, float(row["n"])))
            cache = await conn.fetchrow("SELECT COUNT(*) AS n, COALESCE(SUM(hits),0) AS h FROM semantic_cache")
            samples.extend([
                ("agentworkbench_semantic_cache_entries", {}, float(cache["n"])),
                ("agentworkbench_semantic_cache_hits_total", {}, float(cache["h"])),
            ])
            for row in await conn.fetch("SELECT status, COUNT(*) AS n FROM mcp_tool_events GROUP BY status"):
                samples.append(("agentworkbench_mcp_tool_events_total", {"status": row["status"]}, float(row["n"])))
    return PlainTextResponse(render_prometheus(samples))


@app.get("/v1/admin/overview")
async def admin_overview(request: Request, hours: int = 24, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    _require_admin(actor)
    window = max(1, min(int(hours), 720))
    if not db_pool:
        return {"window_hours": window, "empty": True}
    async with db_pool.acquire() as conn:
        usage = await conn.fetchrow(
            """
            SELECT COUNT(*) AS requests, COALESCE(SUM(total_tokens),0) AS tokens,
                   COALESCE(SUM(cost_usd),0) AS cost
            FROM llm_usage_events
            WHERE created_at >= NOW() - make_interval(hours => $1::int)
            """,
            window,
        )
        cache_hits = await conn.fetchval(
            "SELECT COUNT(*) FROM agent_audit_logs WHERE status='cache_hit' AND created_at >= NOW() - make_interval(hours => $1::int)",
            window,
        )
        audit = await conn.fetch(
            "SELECT status, COUNT(*) AS n FROM agent_audit_logs WHERE created_at >= NOW() - make_interval(hours => $1::int) GROUP BY status",
            window,
        )
        runs = await conn.fetch(
            "SELECT state, COUNT(*) AS n FROM agent_runs WHERE started_at >= NOW() - make_interval(hours => $1::int) GROUP BY state",
            window,
        )
        mcp = await conn.fetch(
            "SELECT status, COUNT(*) AS n FROM mcp_tool_events WHERE created_at >= NOW() - make_interval(hours => $1::int) GROUP BY status",
            window,
        )
        servers = await conn.fetchrow("SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE enabled) AS on FROM mcp_servers")
    return {
        "window_hours": window,
        "usage": {"requests": int(usage["requests"]), "tokens": int(usage["tokens"]), "cost_usd": float(usage["cost"])},
        "cache_hits": int(cache_hits or 0),
        "audit": {r["status"]: int(r["n"]) for r in audit},
        "runs": {r["state"]: int(r["n"]) for r in runs},
        "mcp_events": {r["status"]: int(r["n"]) for r in mcp},
        "mcp_servers": {"total": int(servers["n"]), "enabled": int(servers["on"])},
    }


@app.get("/v1/admin/audit/export")
async def audit_export(
    request: Request,
    hours: int = 24,
    limit: int = 2000,
    format: str = "json",
    x_api_key: Optional[str] = Header(default=None),
):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    _require_admin(actor)
    window = max(1, min(int(hours), 720))
    cap = max(1, min(int(limit), 10000))
    if not db_pool:
        return {"count": 0, "window_hours": window, "rows": []}
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, actor_id, role_used, session_id, domain, execution_path, worker_model_used,
                   task_preview, status, http_status, error_detail, latency_ms,
                   worker_input_tokens, worker_output_tokens, total_tokens, tool_calls,
                   cost_usd, run_id, created_at
            FROM agent_audit_logs
            WHERE created_at >= NOW() - make_interval(hours => $1::int)
            ORDER BY id DESC LIMIT $2
            """,
            window, cap,
        )
    data: list[dict] = []
    for row in rows:
        item = dict(row)
        if item.get("created_at") is not None:
            item["created_at"] = item["created_at"].isoformat()
        data.append(item)
    if format.lower() == "csv":
        buffer = io.StringIO()
        fields = list(data[0].keys()) if data else [
            "id", "actor_id", "role_used", "session_id", "domain", "execution_path",
            "worker_model_used", "task_preview", "status", "http_status", "error_detail",
            "latency_ms", "total_tokens", "cost_usd", "run_id", "created_at",
        ]
        writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(data)
        return PlainTextResponse(buffer.getvalue(), media_type="text/csv")
    return {"count": len(data), "window_hours": window, "rows": data}


@app.post("/v1/admin/audit/prune")
async def audit_prune(days: int = 30, request: Request = None, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    _require_admin(actor)
    if days < 1:
        raise HTTPException(status_code=400, detail="days minimal 1.")
    if not db_pool:
        return {"pruned": True, "days": days, "results": {}}
    targets = {
        "agent_audit_logs": "created_at",
        "llm_usage_events": "created_at",
        "rag_events": "created_at",
        "mcp_tool_events": "created_at",
        "agent_runs": "started_at",
    }
    results: dict[str, str] = {}
    async with db_pool.acquire() as conn:
        for table, column in targets.items():
            results[table] = await conn.execute(
                f"DELETE FROM {table} WHERE {column} < NOW() - make_interval(days => $1::int)",
                int(days),
            )
    return {"pruned": True, "days": days, "results": results}


@app.get("/v1/admin/policies")
async def admin_policies(request: Request, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(_api_key_from(request, x_api_key))
    _require_admin(actor)
    return {
        "roles": {
            name: {
                "domains": sorted(policy.allowed_domains),
                "modes": sorted(policy.allowed_modes),
                "can_use_live_mcp": policy.can_use_live_mcp,
                "can_ingest_rag": policy.can_ingest_rag,
                "can_view_stats": policy.can_view_stats,
                "db_meta_only": policy.db_meta_only,
                "rpm_limit": DEFAULT_ROLE_LIMITS[name][0],
                "daily_token_budget": DEFAULT_ROLE_LIMITS[name][1],
            }
            for name, policy in ROLE_POLICIES.items()
        },
        "approval_required_offensive": APPROVAL_REQUIRED_OFFENSIVE,
        "semantic_cache": {
            "enabled": SEMANTIC_CACHE_ENABLED,
            "ttl_sec": SEMANTIC_CACHE_TTL_SEC,
            "threshold": SEMANTIC_CACHE_THRESHOLD,
        },
        "runtime": {
            "self_check_enabled": SELF_CHECK_ENABLED,
            "quality_min_score": QUALITY_MIN_SCORE,
            "max_plan_steps": MAX_PLAN_STEPS,
            "agent_run_timeout": AGENT_RUN_TIMEOUT,
        },
    }


@app.get("/v1/sessions")
async def list_sessions(x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    if not db_pool:
        return {"sessions": []}
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT session_id, domain, title, updated_at
            FROM agent_sessions
            WHERE owner_id = $1
            ORDER BY updated_at DESC
            LIMIT 40
            """,
            actor.user_id,
        )
    return {
        "sessions": [
            {
                "session_id": r["session_id"],
                "domain": r["domain"],
                "title": r["title"],
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            }
            for r in rows
        ]
    }


@app.get("/v1/sessions/{session_id}/messages")
async def get_session_messages(session_id: str, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    if not db_pool:
        return {"messages": []}
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT m.role, m.content, m.created_at
            FROM agent_messages m
            JOIN agent_sessions s ON s.session_id = m.session_id
            WHERE m.session_id = $1 AND s.owner_id = $2
            ORDER BY m.id ASC
            """,
            session_id,
            actor.user_id,
        )
    return {"messages": [{"role": r["role"], "content": r["content"]} for r in rows]}


@app.delete("/v1/sessions/{session_id}")
async def delete_session(session_id: str, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    if not db_pool:
        return {"deleted": False}
    async with db_pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM agent_sessions WHERE session_id = $1 AND owner_id = $2",
            session_id,
            actor.user_id,
        )
    return {"deleted": True, "session_id": session_id}


class MemoryUpsertRequest(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    content: str = Field(..., min_length=1, max_length=4000)
    domain: str = Field(default="global", max_length=32)


@app.get("/v1/memory")
async def list_memory(x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    if not db_pool:
        return {"memory": []}
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT domain, key, content, updated_at FROM agent_memory WHERE owner_id=$1 ORDER BY updated_at DESC LIMIT 100",
            actor.user_id,
        )
    return {
        "memory": [
            {
                "domain": r["domain"],
                "key": r["key"],
                "content": r["content"],
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            }
            for r in rows
        ]
    }


@app.post("/v1/memory")
async def upsert_memory(req: MemoryUpsertRequest, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    if not db_pool:
        raise HTTPException(status_code=503, detail="Database memori belum siap.")
    domain = req.domain.strip().lower() or "global"
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO agent_memory (owner_id, domain, key, content, updated_at)
            VALUES ($1,$2,$3,$4, NOW())
            ON CONFLICT (owner_id, domain, key)
            DO UPDATE SET content = EXCLUDED.content, updated_at = NOW()
            """,
            actor.user_id,
            domain,
            req.key.strip().lower(),
            req.content.strip(),
        )
    return {"saved": True, "domain": domain, "key": req.key.strip().lower()}


@app.delete("/v1/memory/{key}")
async def delete_memory(key: str, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    if not db_pool:
        return {"deleted": False}
    async with db_pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM agent_memory WHERE owner_id=$1 AND key=$2",
            actor.user_id,
            key.strip().lower(),
        )
    return {"deleted": True, "key": key.strip().lower()}


@app.get("/v1/admin/stats")
async def admin_stats(x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    if not actor.policy.can_view_stats:
        raise HTTPException(status_code=403, detail="Tidak memiliki akses statistik.")
    if not db_pool:
        return {"by_domain": [], "recent": []}
    async with db_pool.acquire() as conn:
        by_domain = await conn.fetch(
            """
            SELECT domain, COUNT(*) AS requests, COALESCE(SUM(total_tokens), 0) AS total_tokens,
                   COALESCE(ROUND(AVG(latency_ms)), 0) AS avg_latency_ms
            FROM agent_audit_logs
            WHERE created_at >= CURRENT_DATE
            GROUP BY domain
            ORDER BY total_tokens DESC
            """
        )
        recent = await conn.fetch(
            """
            SELECT actor_id, domain, worker_model_used, status, total_tokens, latency_ms, created_at
            FROM agent_audit_logs
            ORDER BY id DESC
            LIMIT 15
            """
        )
    return {
        "by_domain": [dict(r) for r in by_domain],
        "recent": [
            {**dict(r), "created_at": r["created_at"].isoformat() if r["created_at"] else None}
            for r in recent
        ],
    }


def _prepare_execution(
    actor: AuthenticatedActor,
    req: AgentRunRequest,
    domain: str,
    history: list[ModelMessage],
) -> tuple[str, Optional[MCPServerStreamableHTTP], str, Optional[str], UsageLimits]:
    skill = skills_cache.get(domain, {})
    sandbox_mount, target_hint = _detect_sandbox_mount(
        domain, req.task, req.context_data, req.use_tools, req.mode, history
    )
    headers = {"Authorization": f"Bearer {MCP_AUTH_TOKEN}"} if MCP_AUTH_TOKEN else {}
    if not MCP_AUTH_TOKEN and (req.use_tools or sandbox_mount):
        raise HTTPException(status_code=503, detail="MCP_AUTH_TOKEN belum dikonfigurasi (fail-closed).")
    if actor.user_id:
        headers["X-Actor-Id"] = actor.user_id
    headers["X-Role"] = actor.role

    if req.use_tools:
        mount = "database-meta" if (domain == "database" and actor.policy.db_meta_only) else domain
        mcp = MCPServerStreamableHTTP(url=f"{MCP_BASE_URL}/{mount}/mcp", headers=headers)
        base_prompt = skill.get("system_prompt") or skill.get("advisory_prompt") or ""
        path_label = f"live_mcp:{mount}"
        limits = UsageLimits(request_limit=skill.get("max_iterations", 5), total_tokens_limit=skill.get("max_tokens", 22000))
    elif sandbox_mount:
        mcp = MCPServerStreamableHTTP(url=f"{MCP_BASE_URL}/{sandbox_mount}/mcp", headers=headers)
        base_prompt = SANDBOX_PROMPTS[sandbox_mount]
        path_label = f"sandbox:{sandbox_mount}"
        is_off_web = req.mode == "offensive" and sandbox_mount == "devsecops-sandbox"
        limits = UsageLimits(
            request_limit=8 if is_off_web else 5,
            total_tokens_limit=30000 if is_off_web else skill.get("max_tokens", 22000),
        )
    else:
        mcp = None
        base_prompt = skill.get("advisory_prompt") or ""
        path_label = "rag_direct" if domain == "office" else "advisory_direct"
        limits = UsageLimits(request_limit=3, total_tokens_limit=skill.get("max_tokens", 20000))

    if req.mode == "offensive":
        base_prompt = base_prompt.rstrip() + OFFENSIVE_MODE_ADDENDUM
    system_prompt = base_prompt.rstrip() + STATIC_SECURITY_FOOTER
    return system_prompt, mcp, path_label, target_hint, limits


def _build_user_prompt(req: AgentRunRequest, extra_sections: list[str]) -> str:
    parts = [req.task.strip()]
    ctx = compress_context(req.context_data, CONTEXT_MAX_CHARS)
    if ctx:
        parts.append(f"<context>\n{ctx}\n</context>")
    parts.extend(extra_sections)
    return "\n\n".join(parts)


@app.post("/v1/agent/run")
async def run_agent(req: AgentRunRequest, x_api_key: Optional[str] = Header(default=None)):
    started = time.perf_counter()
    actor = await tenant_manager.authenticate(x_api_key)
    await tenant_manager.enforce_rate_and_budget(actor)
    await _enforce_quota(actor)
    if req.use_tools and not actor.policy.can_use_live_mcp:
        raise HTTPException(status_code=403, detail=f"RBAC ditolak: role '{actor.role}' tidak diizinkan mengaktifkan Live MCP.")
    if not await _approval_ok(actor, req.approval_id, req.mode):
        raise HTTPException(
            status_code=403,
            detail="Mode offensive memerlukan approval_id berstatus approved (POST /v1/approvals lalu /approve).",
        )

    extra_servers = await _resolve_extra_servers(actor, req.mcp_servers)

    domain = req.domain or await _route_domain(
        req.task, actor.policy.allowed_domains, actor=actor, session_id=req.session_id
    )
    enforce_domain_and_mode(actor.policy, domain, req.mode)
    _enforce_inbound_credential_guard(domain, req.mode, req.task, req.context_data)
    history = await _load_history(actor.user_id, req.session_id, domain)
    system_prompt, mcp, exec_path, target_hint, limits = _prepare_execution(actor, req, domain, history)
    # Reservasi token atomic sebelum eksekusi agar run paralel tidak melewati budget.
    reserved = await tenant_manager.reserve_tokens(actor, int(limits.total_tokens_limit or 0))
    model, model_name, route_decision, used_chain = _select_worker_model(
        domain, req.mode, req.task, len(req.context_data)
    )
    settings = _turn_model_settings(domain, req.mode, model)

    web_target = _extract_web_target_url(req.task, req.context_data, history)
    auth_info = await _mint_ephemeral_auth(actor, req, web_target)
    auth_ref = auth_info["auth_ref"] if auth_info else None

    # Semantic cache (tenant-scoped) hanya untuk jalur advisory tanpa tool/kredensial.
    cache_text = _cache_query_text(domain, req.task, req.context_data)
    cache_hit = None
    if cache_eligible(domain, req.mode, req.use_tools, auth_ref is not None):
        cache_hit = await _semantic_cache_lookup(actor, cache_text, domain, req.mode)
    if cache_hit:
        latency_ms = int((time.perf_counter() - started) * 1000)
        await tenant_manager.settle_tokens(actor, reserved, 0)
        await _revoke_ephemeral_auth(auth_ref, actor.user_id)
        await _log_audit(
            actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
            model_used=str((cache_hit.get("meta") or {}).get("model_used") or "cached"),
            task=req.task, status="cache_hit", http_status=200, latency_ms=latency_ms,
        )
        return {
            "output": cache_hit["response"],
            "domain_used": domain,
            "execution_path": exec_path,
            "model_used": str((cache_hit.get("meta") or {}).get("model_used") or "cached"),
            "latency_ms": latency_ms,
            "routing": _routing_payload(route_decision),
            "cache": {"hit": True, "distance": round(cache_hit["distance"], 4)},
            "token_usage": {"input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0},
            "tool_calls": [],
            "cost_usd": 0.0,
            "fallback": {"used": False, "attempt": 0},
            "budget": await tenant_manager.get_budget_status(actor),
        }

    # Planner & task decomposition (Phase 4).
    steps, plan_model = await _plan_task(actor, req, domain)
    run_id = await _create_run(actor, req.session_id, domain, req.mode, [s.title for s in steps])
    if await _is_cancelled(run_id):
        await _update_run_state(run_id, "cancelled")
        raise RunCancelled("Run dibatalkan sebelum eksekusi.")

    extra: list[str] = []
    if target_hint:
        extra.append(f"<active_target>{target_hint}</active_target>")
    if auth_info:
        extra.append(
            f"<ephemeral_auth>auth_ref={auth_info['auth_ref']} | allowed_origin={auth_info['allowed_origin']} | "
            f"headers={','.join(auth_info.get('header_names', []))} | "
            f"login_set_cookie_audit={'; '.join(auth_info.get('cookie_audit') or ['tidak tersedia'])} "
            f"(Gunakan auth_ref ini pada audit_web_target dan probe_web_endpoint)</ephemeral_auth>"
        )
    if domain == "office":
        rag_ctx, rag_chunks, rag_embed_ms, rag_retrieve_ms = await prefetch_office_context(
            db_pool, MCP_BASE_URL, MCP_AUTH_TOKEN, req.task, actor.user_id
        )
        await _log_rag_event(actor, req.task, rag_chunks, rag_embed_ms, rag_retrieve_ms)
        if rag_ctx:
            extra.append(f"<knowledge_base>\n{rag_ctx}\n</knowledge_base>")

    memory_block = await _load_memory_block(actor, domain)
    if memory_block:
        extra.append(memory_block)

    user_prompt = _build_user_prompt(req, extra)
    agent = _make_agent(model, system_prompt, mcp, extra_servers)

    try:
        if len(steps) > 1:
            # Bounded multi-agent execution: worker per langkah dengan recovery & self-check.
            plan_res = await _execute_plan_steps(
                actor=actor, req=req, domain=domain, system_prompt=system_prompt,
                mcp=mcp, limits=limits, settings=settings, model=model, model_name=model_name,
                steps=steps, run_id=run_id, extra_servers=extra_servers,
            )
            output_text = plan_res["final_text"]
            model_name = plan_res["model_name"]
            in_tok = plan_res["in_tok"]
            out_tok = plan_res["out_tok"]
            tot_tok = plan_res["tot_tok"]
            reasoning_tok = plan_res["reasoning_tok"]
            tool_calls = plan_res["tool_calls"]
            recovered = plan_res["recovered"]
            await _update_run_state(run_id, "completed")
        else:
            if mcp:
                async with agent:
                    result = await asyncio.wait_for(
                        agent.run(user_prompt, message_history=history, usage_limits=limits, model_settings=settings),
                        timeout=AGENT_RUN_TIMEOUT,
                    )
            else:
                result = await asyncio.wait_for(
                    agent.run(user_prompt, message_history=history, usage_limits=limits, model_settings=settings),
                    timeout=AGENT_RUN_TIMEOUT,
                )
            output_text = str(result.output)
            model_name = _resolved_model_name(result, model_name)
            in_tok, out_tok, tot_tok, reasoning_tok = _extract_usage(result.usage())
            tool_calls = _extract_tool_calls(result.all_messages())
            recovered = False
            await _update_run_state(run_id, "completed")
        latency_ms = int((time.perf_counter() - started) * 1000)
        cost_usd, attempt, used_fallback = _cost_and_fallback(model_name, used_chain, in_tok, out_tok)
        budget = await tenant_manager.settle_tokens(actor, reserved, tot_tok)
        await _log_llm_usage(
            actor=actor, stage="worker", domain=domain, session_id=req.session_id,
            model_used=model_name, in_tok=in_tok, out_tok=out_tok,
            reasoning_tok=reasoning_tok, total_tok=tot_tok,
            cost_usd=cost_usd, attempt=attempt, fallback_used=used_fallback,
        )
        await _save_turn(actor.user_id, req.session_id, domain, req.task, output_text)
        await _log_audit(
            actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
            model_used=model_name, task=req.task, status="ok", http_status=200,
            latency_ms=latency_ms, in_tok=in_tok, out_tok=out_tok, total_tok=tot_tok,
            tool_calls=tool_calls, cost_usd=cost_usd, run_id=run_id,
        )
        if cache_eligible(domain, req.mode, req.use_tools, auth_ref is not None):
            await _semantic_cache_store(
                actor, cache_text, domain, req.mode, output_text,
                {"model_used": model_name, "domain": domain, "mode": req.mode},
            )
        return {
            "output": output_text,
            "domain_used": domain,
            "execution_path": exec_path,
            "model_used": model_name,
            "latency_ms": latency_ms,
            "routing": _routing_payload(route_decision),
            "cache": {"hit": False},
            "token_usage": {
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "reasoning_tokens": reasoning_tok,
                "total_tokens": tot_tok,
            },
            "tool_calls": tool_calls,
            "cost_usd": cost_usd,
            "fallback": {"used": used_fallback, "attempt": attempt},
            "recovered": recovered,
            "run_id": run_id,
            "steps": len(steps),
            "budget": budget,
        }
    except RunCancelled as e:
        latency_ms = int((time.perf_counter() - started) * 1000)
        await tenant_manager.settle_tokens(actor, reserved, None)
        await _update_run_state(run_id, "cancelled")
        await _log_audit(
            actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
            model_used=model_name, task=req.task, status="cancelled", http_status=409,
            latency_ms=latency_ms, error_detail=str(e), run_id=run_id,
        )
        raise HTTPException(status_code=409, detail=str(e))
    except asyncio.TimeoutError:
        latency_ms = int((time.perf_counter() - started) * 1000)
        await tenant_manager.settle_tokens(actor, reserved, None)
        await _update_run_state(run_id, "failed", f"timeout {AGENT_RUN_TIMEOUT}s")
        await _log_audit(
            actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
            model_used=model_name, task=req.task, status="timeout", http_status=504,
            latency_ms=latency_ms, error_detail=f"AGENT_RUN_TIMEOUT={AGENT_RUN_TIMEOUT}s",
            run_id=run_id,
        )
        raise HTTPException(status_code=504, detail="Batas waktu eksekusi agent tercapai.")
    except UsageLimitExceeded as e:
        burned = _extract_burned_tokens(e)
        latency_ms = int((time.perf_counter() - started) * 1000)
        await tenant_manager.settle_tokens(actor, reserved, burned)
        await _update_run_state(run_id, "failed", f"limit_exceeded: {e}")
        await _log_audit(
            actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
            model_used=model_name, task=req.task, status="limit_exceeded", http_status=429,
            latency_ms=latency_ms, out_tok=burned, total_tok=burned, error_detail=str(e),
            run_id=run_id,
        )
        raise HTTPException(status_code=429, detail=f"Batas keamanan token/iterasi tercapai: {e}")
    except GatewayModelError as e:
        latency_ms = int((time.perf_counter() - started) * 1000)
        await tenant_manager.settle_tokens(actor, reserved, None)
        await _update_run_state(run_id, "failed", str(e)[:500])
        await _log_audit(
            actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
            model_used=model_name, task=req.task, status="upstream_error", http_status=502,
            latency_ms=latency_ms, error_detail=str(e)[:2000],
            run_id=run_id,
        )
        raise HTTPException(status_code=502, detail=str(e))
    except Exception as e:
        # Termasuk FallbackExceptionGroup: ubah jadi pesan yang bisa ditindaklanjuti.
        friendly = failure_from(e)
        latency_ms = int((time.perf_counter() - started) * 1000)
        logger.exception("Agent run error")
        await tenant_manager.settle_tokens(actor, reserved, None)
        await _update_run_state(run_id, "failed", str(friendly)[:500])
        await _log_audit(
            actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
            model_used=model_name, task=req.task, status="error", http_status=502,
            latency_ms=latency_ms, error_detail=str(friendly)[:2000],
            run_id=run_id,
        )
        raise HTTPException(status_code=502, detail=str(friendly))
    finally:
        await _revoke_ephemeral_auth(auth_ref, actor.user_id)


@app.post("/v1/agent/stream")
async def stream_agent(req: AgentRunRequest, x_api_key: Optional[str] = Header(default=None)):
    actor = await tenant_manager.authenticate(x_api_key)
    await tenant_manager.enforce_rate_and_budget(actor)
    if req.use_tools and not actor.policy.can_use_live_mcp:
        raise HTTPException(status_code=403, detail=f"RBAC ditolak: role '{actor.role}' tidak diizinkan mengaktifkan Live MCP.")
    if not await _approval_ok(actor, req.approval_id, req.mode):
        raise HTTPException(
            status_code=403,
            detail="Mode offensive memerlukan approval_id berstatus approved (POST /v1/approvals lalu /approve).",
        )

    extra_servers = await _resolve_extra_servers(actor, req.mcp_servers)

    def _sse(event: str, data: dict) -> str:
        return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    async def event_gen():
        started = time.perf_counter()
        domain = req.domain or "code"
        exec_path = "advisory_direct"
        model_name = WORKER_CHAIN[0]
        auth_ref: Optional[str] = None
        reserved = 0
        try:
            yield _sse("status", {"stage": "routing"})
            router_skipped = req.domain is not None
            domain = req.domain or await _route_domain(
                req.task, actor.policy.allowed_domains, actor=actor, session_id=req.session_id
            )
            enforce_domain_and_mode(actor.policy, domain, req.mode)
            _enforce_inbound_credential_guard(domain, req.mode, req.task, req.context_data)

            history = await _load_history(actor.user_id, req.session_id, domain)
            system_prompt, mcp, exec_path, target_hint, limits = _prepare_execution(actor, req, domain, history)
            reserved = await tenant_manager.reserve_tokens(actor, int(limits.total_tokens_limit or 0))
            yield _sse("lifecycle", {"stage": "budget_reserved", "tokens": reserved})
            steps, _plan_model = await _plan_task(actor, req, domain)
            run_id = await _create_run(actor, req.session_id, domain, req.mode, [s.title for s in steps])
            yield _sse("lifecycle", {"stage": "planned", "steps": len(steps), "run_id": run_id})
            model, model_name, route_decision, used_chain = _select_worker_model(
                domain, req.mode, req.task, len(req.context_data)
            )
            settings = _turn_model_settings(domain, req.mode, model)

            web_target = _extract_web_target_url(req.task, req.context_data, history)
            auth_info = await _mint_ephemeral_auth(actor, req, web_target)
            auth_ref = auth_info["auth_ref"] if auth_info else None
            if auth_info:
                yield _sse("lifecycle", {"stage": "auth_guard_minted"})

            # Semantic cache (tenant-scoped) untuk jalur advisory tanpa tool/kredensial.
            cache_text = _cache_query_text(domain, req.task, req.context_data)
            cache_hit = None
            if cache_eligible(domain, req.mode, req.use_tools, auth_ref is not None):
                cache_hit = await _semantic_cache_lookup(actor, cache_text, domain, req.mode)
            if cache_hit:
                await tenant_manager.settle_tokens(actor, reserved, 0)
                await _revoke_ephemeral_auth(auth_ref, actor.user_id)
                latency_ms = int((time.perf_counter() - started) * 1000)
                await _log_audit(
                    actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
                    model_used=str((cache_hit.get("meta") or {}).get("model_used") or "cached"),
                    task=req.task, status="cache_hit", http_status=200, latency_ms=latency_ms,
                )
                yield _sse("lifecycle", {"stage": "cache_hit", "distance": round(cache_hit["distance"], 4)})
                yield _sse("delta", {"text": cache_hit["response"]})
                yield _sse("done", {
                    "domain_used": domain,
                    "execution_path": exec_path,
                    "model_used": str((cache_hit.get("meta") or {}).get("model_used") or "cached"),
                    "latency_ms": latency_ms,
                    "routing": _routing_payload(route_decision),
                    "cache": {"hit": True, "distance": round(cache_hit["distance"], 4)},
                    "tool_calls": [],
                    "token_usage": {"input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0},
                    "cost_usd": 0.0,
                    "fallback": {"used": False, "attempt": 0},
                    "budget": await tenant_manager.get_budget_status(actor),
                })
                return

            yield _sse("meta", {
                "actor_id": actor.user_id,
                "role_used": actor.role,
                "domain_used": domain,
                "execution_path": exec_path,
                "model_used": model_name,
                "router_skipped": router_skipped,
                "routing": _routing_payload(route_decision),
                "session_id": req.session_id,
            })

            extra: list[str] = []
            if target_hint:
                extra.append(f"<active_target>{target_hint}</active_target>")
            if auth_info:
                extra.append(
                    f"<ephemeral_auth>auth_ref={auth_info['auth_ref']} | allowed_origin={auth_info['allowed_origin']} | "
                    f"headers={','.join(auth_info.get('header_names', []))} | "
                    f"login_set_cookie_audit={'; '.join(auth_info.get('cookie_audit') or ['tidak tersedia'])} "
                    f"(Gunakan auth_ref ini pada audit_web_target dan probe_web_endpoint)</ephemeral_auth>"
                )
            if domain == "office":
                yield _sse("status", {"stage": "retrieving_rag"})
                rag_ctx, rag_chunks, rag_embed_ms, rag_retrieve_ms = await prefetch_office_context(
                    db_pool, MCP_BASE_URL, MCP_AUTH_TOKEN, req.task, actor.user_id
                )
                await _log_rag_event(actor, req.task, rag_chunks, rag_embed_ms, rag_retrieve_ms)
                yield _sse("lifecycle", {
                    "stage": "rag_prefetched",
                    "chunks": rag_chunks,
                    "embed_ms": rag_embed_ms,
                    "retrieve_ms": rag_retrieve_ms,
                })
                if rag_ctx:
                    extra.append(f"<knowledge_base>\n{rag_ctx}\n</knowledge_base>")

            memory_block = await _load_memory_block(actor, domain)
            if memory_block:
                extra.append(memory_block)

            user_prompt = _build_user_prompt(req, extra)
            agent = _make_agent(model, system_prompt, mcp, extra_servers)

            full_chunks: list[str] = []
            if mcp:
                yield _sse("status", {"stage": "executing_mcp_tools" if req.use_tools else "executing_sandbox_mcp", "domain": domain})
                async with agent:
                    result = await agent.run(user_prompt, message_history=history, usage_limits=limits, model_settings=settings)
                text_out = str(result.output)
                full_chunks.append(text_out)
                yield _sse("delta", {"text": text_out})
                in_tok, out_tok, tot_tok, reasoning_tok = _extract_usage(result.usage())
            else:
                yield _sse("status", {"stage": "streaming"})
                async with agent.run_stream(user_prompt, message_history=history, usage_limits=limits, model_settings=settings) as stream_res:
                    async for delta in stream_res.stream_text(delta=True):
                        if delta:
                            if await _is_cancelled(run_id):
                                raise RunCancelled("Run dibatalkan oleh operator.")
                            full_chunks.append(delta)
                            yield _sse("delta", {"text": delta})
                    in_tok, out_tok, tot_tok, reasoning_tok = _extract_usage(stream_res.usage())

            final_text = "".join(full_chunks)
            model_name = _resolved_model_name(stream_res if not mcp else result, model_name)
            tool_calls = _extract_tool_calls(
                (result if mcp else stream_res).all_messages()
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            cost_usd, attempt, used_fallback = _cost_and_fallback(model_name, used_chain, in_tok, out_tok)
            budget = await tenant_manager.settle_tokens(actor, reserved, tot_tok)
            await _log_llm_usage(
                actor=actor, stage="worker", domain=domain, session_id=req.session_id,
                model_used=model_name, in_tok=in_tok, out_tok=out_tok,
                reasoning_tok=reasoning_tok, total_tok=tot_tok,
                cost_usd=cost_usd, attempt=attempt, fallback_used=used_fallback,
            )
            await _save_turn(actor.user_id, req.session_id, domain, req.task, final_text)
            await _log_audit(
                actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
                model_used=model_name, task=req.task, status="ok", http_status=200,
                latency_ms=latency_ms, in_tok=in_tok, out_tok=out_tok, total_tok=tot_tok,
                tool_calls=tool_calls, cost_usd=cost_usd, run_id=run_id,
            )
            await _update_run_state(run_id, "completed")
            if cache_eligible(domain, req.mode, req.use_tools, auth_ref is not None):
                await _semantic_cache_store(
                    actor, cache_text, domain, req.mode, final_text,
                    {"model_used": model_name, "domain": domain, "mode": req.mode},
                )
            yield _sse("done", {
                "domain_used": domain,
                "execution_path": exec_path,
                "model_used": model_name,
                "latency_ms": latency_ms,
                "routing": _routing_payload(route_decision),
                "cache": {"hit": False},
                "tool_calls": tool_calls,
                "token_usage": {
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "reasoning_tokens": reasoning_tok,
                    "total_tokens": tot_tok,
                },
                "cost_usd": cost_usd,
                "fallback": {"used": used_fallback, "attempt": attempt},
                "recovered": False,
                "run_id": run_id,
                "steps": len(steps),
                "budget": budget,
            })
        except RunCancelled as e:
            await tenant_manager.settle_tokens(actor, reserved, None)
            await _update_run_state(run_id, "cancelled")
            yield _sse("error", {"status": 409, "detail": str(e)})
        except asyncio.CancelledError:
            # Klien memutus koneksi: catat pembatalan dan lepaskan reservasi.
            try:
                await asyncio.shield(tenant_manager.settle_tokens(actor, reserved, None))
                await asyncio.shield(_update_run_state(run_id, "cancelled"))
                await asyncio.shield(_log_audit(
                    actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
                    model_used=model_name, task=req.task, status="cancelled", http_status=499,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                ))
            except Exception:
                pass
            raise
        except UsageLimitExceeded as e:
            burned = _extract_burned_tokens(e)
            latency_ms = int((time.perf_counter() - started) * 1000)
            await tenant_manager.settle_tokens(actor, reserved, burned)
            await _update_run_state(run_id, "failed", f"limit_exceeded: {e}")
            await _log_audit(
                actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
                model_used=model_name, task=req.task, status="limit_exceeded", http_status=429,
                latency_ms=latency_ms, out_tok=burned, total_tok=burned, error_detail=str(e),
            )
            yield _sse("error", {"status": 429, "detail": f"Batas keamanan token/iterasi tercapai: {e}"})
        except HTTPException as e:
            await tenant_manager.settle_tokens(actor, reserved, None)
            await _update_run_state(run_id, "failed", str(e.detail)[:500])
            yield _sse("error", {"status": e.status_code, "detail": e.detail})
        except Exception as e:
            # Termasuk FallbackExceptionGroup dari FallbackModel: tampilkan
            # ringkasan per-model, bukan "All models ... failed (3 sub-exceptions)".
            friendly = failure_from(e)
            latency_ms = int((time.perf_counter() - started) * 1000)
            logger.exception("Stream error")
            await tenant_manager.settle_tokens(actor, reserved, None)
            await _update_run_state(run_id, "failed", str(friendly)[:500])
            await _log_audit(
                actor=actor, session_id=req.session_id, domain=domain, execution_path=exec_path,
                model_used=model_name, task=req.task, status="upstream_error", http_status=502,
                latency_ms=latency_ms, error_detail=str(friendly)[:2000],
            )
            yield _sse("error", {"status": 502, "detail": str(friendly)})
        finally:
            await _revoke_ephemeral_auth(auth_ref, actor.user_id)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


if STATIC_WEB_DIR.exists() and (STATIC_WEB_DIR / "index.html").exists():
    assets_dir = STATIC_WEB_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        if full_path.startswith(("v1/", "health", "docs", "openapi.json", "models", "ready")):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        candidate = (STATIC_WEB_DIR / full_path).resolve()
        if full_path and str(candidate).startswith(str(STATIC_WEB_DIR.resolve())) and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(STATIC_WEB_DIR / "index.html"))
