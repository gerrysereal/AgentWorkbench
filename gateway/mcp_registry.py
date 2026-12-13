"""MCP Hybrid Integration: registry, remote/local connectors, encrypted credentials,
tool discovery, permission checks, dan observability tool call."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from typing import Any, Callable, Optional

from cryptography.fernet import Fernet

logger = logging.getLogger("mcp-registry")

BUILTIN_MOUNTS: list[tuple[str, str]] = [
    ("infra", "Infra (Docker host)"),
    ("devsecops", "DevSecOps (workspace audit)"),
    ("database", "Database (read-only)"),
    ("database-meta", "Database metadata"),
    ("code", "Code workspace"),
    ("office", "Office knowledge base"),
    ("devsecops-sandbox", "DevSecOps sandbox"),
    ("database-sandbox", "Database sandbox"),
]

_FERNET: Optional[Fernet] = None


def _fernet() -> Fernet:
    global _FERNET
    if _FERNET is None:
        raw = (os.getenv("MCP_CREDENTIALS_KEY") or os.getenv("VAULT_ENCRYPTION_KEY") or "").strip()
        try:
            _FERNET = Fernet(raw.encode("utf-8")) if raw else Fernet(Fernet.generate_key())
        except Exception as e:
            logger.warning("MCP_CREDENTIALS_KEY tidak valid, pakai key ephemeral: %s", e)
            _FERNET = Fernet(Fernet.generate_key())
    return _FERNET


def encrypt_secrets(obj: Optional[dict]) -> Optional[str]:
    if not obj:
        return None
    return _fernet().encrypt(json.dumps(obj).encode("utf-8")).decode("utf-8")


def decrypt_secrets(token: Optional[str]) -> dict:
    if not token:
        return {}
    try:
        data = json.loads(_fernet().decrypt(token.encode("utf-8")).decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:
        logger.warning("Gagal dekripsi kredensial MCP: %s", e)
        return {}


def mask_secret(value: str) -> str:
    v = value or ""
    if not v:
        return ""
    if len(v) <= 6:
        return "***"
    return f"{v[:3]}...{v[-3:]}"


def role_allowed(server: dict, role: str) -> bool:
    if role == "admin":
        return True
    roles = server.get("allowed_roles") or []
    return not roles or role in roles


def filter_tools(tools: list[dict], allowed: list[str]) -> list[dict]:
    if not allowed:
        return tools
    allow = {str(t).strip().lower() for t in allowed}
    return [t for t in tools if str(t.get("name", "")).lower() in allow]


def public_server(row: dict) -> dict:
    last = row.get("last_checked_at")
    return {
        "server_id": row.get("server_id"),
        "name": row.get("name"),
        "transport": row.get("transport"),
        "endpoint": row.get("endpoint"),
        "args": row.get("args") or [],
        "builtin": bool(row.get("builtin")),
        "enabled": bool(row.get("enabled")),
        "allowed_roles": row.get("allowed_roles") or [],
        "allowed_tools": row.get("allowed_tools") or [],
        "header_names": sorted((row.get("_headers") or {}).keys()),
        "env_names": sorted((row.get("_env") or {}).keys()),
        "has_credentials": bool(row.get("headers_enc") or row.get("env_enc")),
        "last_status": row.get("last_status") or "unknown",
        "last_checked_at": last.isoformat() if hasattr(last, "isoformat") else None,
    }


class MCPRegistry:
    def __init__(self, get_pool: Callable[[], Any], base_url: str, token: str):
        self._get_pool = get_pool
        self.base_url = (base_url or "").rstrip("/")
        self.token = (token or "").strip()

    @property
    def pool(self):
        return self._get_pool()

    async def ensure_schema(self) -> None:
        pool = self.pool
        if not pool:
            return
        async with pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mcp_servers (
                    server_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    transport TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    args JSONB NOT NULL DEFAULT '[]'::jsonb,
                    headers_enc TEXT,
                    env_enc TEXT,
                    allowed_roles JSONB NOT NULL DEFAULT '[]'::jsonb,
                    allowed_tools JSONB NOT NULL DEFAULT '[]'::jsonb,
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    builtin BOOLEAN NOT NULL DEFAULT FALSE,
                    last_status TEXT NOT NULL DEFAULT 'unknown',
                    last_checked_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
            for mount, name in BUILTIN_MOUNTS:
                await conn.execute(
                    """
                    INSERT INTO mcp_servers (server_id, name, transport, endpoint, builtin, enabled)
                    VALUES ($1, $2, 'http', $3, TRUE, TRUE)
                    ON CONFLICT (server_id) DO UPDATE
                        SET endpoint = EXCLUDED.endpoint, name = EXCLUDED.name
                    """,
                    f"builtin-{mount}", name, f"{self.base_url}/{mount}/mcp",
                )

    @staticmethod
    def _to_dict(row: Any) -> dict:
        data = dict(row)
        for key in ("args", "allowed_roles", "allowed_tools"):
            value = data.get(key)
            if isinstance(value, str):
                try:
                    data[key] = json.loads(value)
                except Exception:
                    data[key] = []
        data["_headers"] = decrypt_secrets(data.get("headers_enc"))
        data["_env"] = decrypt_secrets(data.get("env_enc"))
        return data

    async def get_server(self, server_id: str) -> Optional[dict]:
        pool = self.pool
        if not pool or not server_id:
            return None
        async with pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM mcp_servers WHERE server_id = $1", server_id)
        return self._to_dict(row) if row else None

    async def list_servers(self, role: str) -> list[dict]:
        pool = self.pool
        if not pool:
            return []
        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM mcp_servers ORDER BY builtin DESC, name ASC")
        out: list[dict] = []
        for row in rows:
            server = self._to_dict(row)
            if role != "admin" and (not server.get("enabled") or not role_allowed(server, role)):
                continue
            out.append(public_server(server))
        return out

    async def upsert_server(
        self,
        *,
        server_id: Optional[str],
        name: str,
        transport: str,
        endpoint: str,
        args: list[str],
        headers: Optional[dict],
        env: Optional[dict],
        allowed_roles: list[str],
        allowed_tools: list[str],
        enabled: bool,
    ) -> dict:
        pool = self.pool
        if not pool:
            raise RuntimeError("Database registry belum siap.")
        if transport not in ("http", "stdio"):
            raise ValueError("transport harus 'http' atau 'stdio'.")
        sid = (server_id or f"mcp_{secrets.token_hex(6)}").strip()
        async with pool.acquire() as conn:
            existing = await conn.fetchrow("SELECT * FROM mcp_servers WHERE server_id = $1", sid)
            if existing and bool(existing["builtin"]):
                raise ValueError("Server builtin tidak dapat diubah lewat API.")
            headers_enc = encrypt_secrets(headers) if headers is not None else (existing["headers_enc"] if existing else None)
            env_enc = encrypt_secrets(env) if env is not None else (existing["env_enc"] if existing else None)
            await conn.execute(
                """
                INSERT INTO mcp_servers
                    (server_id, name, transport, endpoint, args, headers_enc, env_enc,
                     allowed_roles, allowed_tools, enabled)
                VALUES ($1,$2,$3,$4,$5::jsonb,$6,$7,$8::jsonb,$9::jsonb,$10)
                ON CONFLICT (server_id) DO UPDATE SET
                    name = EXCLUDED.name, transport = EXCLUDED.transport,
                    endpoint = EXCLUDED.endpoint, args = EXCLUDED.args,
                    headers_enc = EXCLUDED.headers_enc, env_enc = EXCLUDED.env_enc,
                    allowed_roles = EXCLUDED.allowed_roles, allowed_tools = EXCLUDED.allowed_tools,
                    enabled = EXCLUDED.enabled, updated_at = NOW()
                """,
                sid, name.strip()[:120], transport, endpoint.strip(),
                json.dumps(args or []), headers_enc, env_enc,
                json.dumps(allowed_roles or []), json.dumps(allowed_tools or []), bool(enabled),
            )
            row = await conn.fetchrow("SELECT * FROM mcp_servers WHERE server_id = $1", sid)
        return public_server(self._to_dict(row))

    async def delete_server(self, server_id: str) -> bool:
        pool = self.pool
        if not pool:
            return False
        async with pool.acquire() as conn:
            row = await conn.fetchrow("SELECT builtin FROM mcp_servers WHERE server_id = $1", server_id)
            if not row:
                return False
            if row["builtin"]:
                raise ValueError("Server builtin tidak dapat dihapus.")
            await conn.execute("DELETE FROM mcp_servers WHERE server_id = $1", server_id)
        return True

    async def set_enabled(self, server_id: str, enabled: bool) -> Optional[dict]:
        pool = self.pool
        if not pool:
            return None
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE mcp_servers SET enabled = $1, updated_at = NOW() WHERE server_id = $2",
                bool(enabled), server_id,
            )
            row = await conn.fetchrow("SELECT * FROM mcp_servers WHERE server_id = $1", server_id)
        return public_server(self._to_dict(row)) if row else None

    def _client(self, server: dict, role: str, actor_id: str):
        from pydantic_ai.mcp import MCPServerStdio, MCPServerStreamableHTTP

        if server.get("transport") == "stdio":
            env = server.get("_env") or None
            return MCPServerStdio(
                command=server["endpoint"],
                args=list(server.get("args") or []),
                env=env,
                timeout=10,
            )
        headers = dict(server.get("_headers") or {})
        if self.token and server.get("builtin"):
            headers.setdefault("Authorization", f"Bearer {self.token}")
        if actor_id:
            headers.setdefault("X-Actor-Id", actor_id)
        if role:
            headers.setdefault("X-Role", role)
        return MCPServerStreamableHTTP(
            url=server["endpoint"], headers=headers or None, timeout=10
        )

    async def _list_tools(self, server: dict, role: str, actor_id: str, timeout: float) -> list[dict]:
        client = self._client(server, role, actor_id)
        async with client:
            tools = await asyncio.wait_for(client.list_tools(), timeout=timeout)
        out: list[dict] = []
        for tool in tools or []:
            out.append(
                {
                    "name": str(getattr(tool, "name", "")),
                    "description": str(getattr(tool, "description", "") or "")[:300],
                    "input_schema": getattr(tool, "inputSchema", None) or {},
                }
            )
        return out

    async def _mark(self, server_id: Optional[str], status: str) -> None:
        pool = self.pool
        if not pool or not server_id:
            return
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE mcp_servers SET last_status=$1, last_checked_at=NOW() WHERE server_id=$2",
                    status, server_id,
                )
        except Exception as e:
            logger.warning("mark status gagal: %s", e)

    async def discover(
        self,
        server: dict,
        *,
        role: str,
        actor_id: str,
        timeout: float = 15.0,
    ) -> dict:
        started = time.perf_counter()
        status = "ok"
        error: Optional[str] = None
        tools: list[dict] = []
        try:
            if not server.get("enabled"):
                raise PermissionError("Server sedang disabled (lifecycle).")
            if not role_allowed(server, role):
                raise PermissionError("Role tidak diizinkan memakai server ini.")
            tools = await self._list_tools(server, role, actor_id, timeout)
            tools = filter_tools(tools, server.get("allowed_tools") or [])
        except Exception as e:
            status = "error"
            error = str(e)[:300]
        duration = int((time.perf_counter() - started) * 1000)
        await self._mark(server.get("server_id"), status)
        await self.log_event(
            actor_id=actor_id,
            server_id=server.get("server_id"),
            server_name=server.get("name"),
            tool_name=None,
            status="discovery_" + status,
            duration_ms=duration,
            error=error,
        )
        return {
            "server_id": server.get("server_id"),
            "server_name": server.get("name"),
            "status": status,
            "duration_ms": duration,
            "tools": tools,
            "error": error,
        }

    async def build_clients(self, server_ids: list[str], role: str, actor_id: str) -> list[Any]:
        clients: list[Any] = []
        for sid in server_ids or []:
            server = await self.get_server(sid)
            if not server:
                continue
            if not server.get("enabled") or not role_allowed(server, role):
                continue
            clients.append(self._client(server, role, actor_id))
        return clients

    async def discover_all(self, *, role: str, actor_id: str, max_servers: int = 12) -> list[dict]:
        servers = await self.list_servers(role)
        aggregated: list[dict] = []
        for summary in servers[:max_servers]:
            if not summary.get("enabled"):
                continue
            server = await self.get_server(summary["server_id"])
            if not server:
                continue
            result = await self.discover(server, role=role, actor_id=actor_id, timeout=8)
            for tool in result["tools"]:
                aggregated.append(
                    {
                        **tool,
                        "server_id": summary["server_id"],
                        "server_name": summary["name"],
                    }
                )
        return aggregated

    async def log_event(
        self,
        *,
        actor_id: Optional[str],
        server_id: Optional[str],
        server_name: Optional[str],
        tool_name: Optional[str],
        status: str,
        duration_ms: int,
        error: Optional[str] = None,
    ) -> None:
        pool = self.pool
        if not pool:
            return
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO mcp_tool_events
                        (actor_id, server_id, server_name, tool_name, status, duration_ms, error)
                    VALUES ($1,$2,$3,$4,$5,$6,$7)
                    """,
                    actor_id,
                    server_id,
                    server_name,
                    tool_name,
                    status,
                    max(0, int(duration_ms)),
                    error,
                )
        except Exception as e:
            logger.warning("log_event gagal: %s", e)

    async def recent_events(
        self,
        *,
        actor_id: str,
        role: str,
        limit: int = 50,
        server_id: Optional[str] = None,
    ) -> list[dict]:
        pool = self.pool
        if not pool:
            return []
        query = (
            "SELECT id, actor_id, server_id, server_name, tool_name, status, duration_ms, error, created_at "
            "FROM mcp_tool_events"
        )
        conditions: list[str] = []
        params: list[Any] = []
        if role != "admin":
            params.append(actor_id)
            conditions.append(f"actor_id = ${len(params)}")
        if server_id:
            params.append(server_id)
            conditions.append(f"server_id = ${len(params)}")
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        params.append(max(1, min(int(limit), 200)))
        query += f" ORDER BY id DESC LIMIT ${len(params)}"
        async with pool.acquire() as conn:
            rows = await conn.fetch(query, *params)
        return [
            {
                "id": r["id"],
                "actor_id": r["actor_id"],
                "server_id": r["server_id"],
                "server_name": r["server_name"],
                "tool_name": r["tool_name"],
                "status": r["status"],
                "duration_ms": r["duration_ms"],
                "error": r["error"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]