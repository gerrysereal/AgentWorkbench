"""Centralized billing, BYOK, quota, dan cost analytics (Phase 11)."""

from __future__ import annotations

import secrets
from typing import Any, Callable, Optional

from mcp_registry import decrypt_secrets, encrypt_secrets, mask_secret

PLAN_LIMITS: dict[str, tuple[int, float]] = {
    "free": (200_000, 5.0),
    "pro": (2_000_000, 50.0),
    "team": (20_000_000, 500.0),
    "unlimited": (0, 0.0),
}


def default_plan(role: str) -> str:
    return "unlimited" if role == "admin" else "free"


def quota_status(used_tokens: int, used_cost: float, token_quota: int, cost_quota: float) -> dict:
    token_ok = token_quota <= 0 or used_tokens < token_quota
    cost_ok = cost_quota <= 0 or used_cost < cost_quota
    return {
        "ok": token_ok and cost_ok,
        "used_tokens": used_tokens,
        "used_cost": round(float(used_cost), 6),
        "token_quota": token_quota,
        "cost_quota": cost_quota,
    }


def match_byok(entries: list[dict], model: str) -> Optional[dict]:
    target = (model or "").strip().lower()
    if not target:
        return None
    for entry in entries or []:
        prefix = (entry.get("model_prefix") or "").strip().lower()
        if prefix and target.startswith(prefix):
            return entry
    return None


class BillingManager:
    def __init__(self, get_pool: Callable[[], Any]):
        self._get_pool = get_pool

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
                CREATE TABLE IF NOT EXISTS billing_accounts (
                    owner_id TEXT PRIMARY KEY,
                    plan TEXT NOT NULL DEFAULT 'free',
                    monthly_token_quota BIGINT NOT NULL DEFAULT 200000,
                    monthly_cost_quota NUMERIC(14,6) NOT NULL DEFAULT 5,
                    balance_usd NUMERIC(14,6) NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS billing_ledger (
                    id BIGSERIAL PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    amount_usd NUMERIC(14,6) NOT NULL DEFAULT 0,
                    tokens BIGINT NOT NULL DEFAULT 0,
                    note TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS byok_keys (
                    key_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'openai',
                    base_url TEXT,
                    api_key_enc TEXT NOT NULL,
                    model_prefix TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            await conn.execute(
                "ALTER TABLE llm_usage_events ADD COLUMN IF NOT EXISTS billing_mode TEXT NOT NULL DEFAULT 'platform'"
            )
            await conn.execute(
                "ALTER TABLE llm_usage_events ADD COLUMN IF NOT EXISTS provider TEXT"
            )

    async def get_account(self, owner_id: str, role: str = "viewer") -> dict:
        pool = self.pool
        if not pool:
            return {"owner_id": owner_id, "plan": default_plan(role), "monthly_token_quota": 0,
                    "monthly_cost_quota": 0.0, "balance_usd": 0.0, "status": "active"}
        plan = default_plan(role)
        token_quota, cost_quota = PLAN_LIMITS[plan]
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO billing_accounts (owner_id, plan, monthly_token_quota, monthly_cost_quota)
                VALUES ($1,$2,$3,$4)
                ON CONFLICT (owner_id) DO NOTHING
                """,
                owner_id, plan, token_quota, cost_quota,
            )
            row = await conn.fetchrow("SELECT * FROM billing_accounts WHERE owner_id=$1", owner_id)
        return {
            "owner_id": row["owner_id"],
            "plan": row["plan"],
            "monthly_token_quota": int(row["monthly_token_quota"]),
            "monthly_cost_quota": float(row["monthly_cost_quota"]),
            "balance_usd": float(row["balance_usd"]),
            "status": row["status"],
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        }

    async def set_plan(self, owner_id: str, plan: str, token_quota: Optional[int] = None, cost_quota: Optional[float] = None) -> dict:
        pool = self.pool
        if not pool:
            raise RuntimeError("Database billing belum siap.")
        if plan not in PLAN_LIMITS:
            raise ValueError(f"Plan harus salah satu: {', '.join(PLAN_LIMITS)}")
        d_tokens, d_cost = PLAN_LIMITS[plan]
        tokens = d_tokens if token_quota is None else max(0, int(token_quota))
        cost = d_cost if cost_quota is None else max(0.0, float(cost_quota))
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO billing_accounts (owner_id, plan, monthly_token_quota, monthly_cost_quota, updated_at)
                VALUES ($1,$2,$3,$4,NOW())
                ON CONFLICT (owner_id) DO UPDATE SET
                    plan=EXCLUDED.plan, monthly_token_quota=EXCLUDED.monthly_token_quota,
                    monthly_cost_quota=EXCLUDED.monthly_cost_quota, updated_at=NOW()
                """,
                owner_id, plan, tokens, cost,
            )
        return await self.get_account(owner_id, "viewer")

    async def topup(self, owner_id: str, amount_usd: float, note: str = "") -> dict:
        pool = self.pool
        if not pool:
            raise RuntimeError("Database billing belum siap.")
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE billing_accounts SET balance_usd = balance_usd + $1, updated_at=NOW() WHERE owner_id=$2",
                float(amount_usd), owner_id,
            )
            await conn.execute(
                "INSERT INTO billing_ledger (owner_id, kind, amount_usd, note) VALUES ($1,'topup',$2,$3)",
                owner_id, float(amount_usd), note[:200],
            )
        return await self.get_account(owner_id, "viewer")

    async def check_quota(self, owner_id: str, role: str) -> dict:
        account = await self.get_account(owner_id, role)
        pool = self.pool
        if not pool:
            return quota_status(0, 0.0, 0, 0.0)
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT COALESCE(SUM(total_tokens),0) AS t, COALESCE(SUM(cost_usd),0) AS c
                FROM llm_usage_events
                WHERE actor_id=$1 AND billing_mode='platform' AND created_at >= date_trunc('month', NOW())
                """,
                owner_id,
            )
        return quota_status(
            int(row["t"]), float(row["c"]),
            account["monthly_token_quota"], account["monthly_cost_quota"],
        )

    async def ledger(self, owner_id: str, limit: int = 50) -> list[dict]:
        pool = self.pool
        if not pool:
            return []
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, kind, amount_usd, tokens, note, created_at FROM billing_ledger WHERE owner_id=$1 ORDER BY id DESC LIMIT $2",
                owner_id, max(1, min(int(limit), 200)),
            )
        return [
            {"id": r["id"], "kind": r["kind"], "amount_usd": float(r["amount_usd"]),
             "tokens": int(r["tokens"]), "note": r["note"],
             "created_at": r["created_at"].isoformat() if r["created_at"] else None}
            for r in rows
        ]

    async def dashboard(self, owner_id: str, days: int = 30) -> dict:
        account = await self.get_account(owner_id)
        pool = self.pool
        if not pool:
            return {"account": account, "series": [], "by_mode": {}, "top_models": [], "top_domains": []}
        window = max(1, min(int(days), 180))
        async with pool.acquire() as conn:
            series = await conn.fetch(
                """
                SELECT created_at::date AS d, COALESCE(SUM(total_tokens),0) AS tokens,
                       COALESCE(SUM(cost_usd),0) AS cost, COUNT(*) AS req
                FROM llm_usage_events
                WHERE actor_id=$1 AND created_at >= NOW() - make_interval(days => $2::int)
                GROUP BY d ORDER BY d
                """,
                owner_id, window,
            )
            by_mode = await conn.fetch(
                """
                SELECT billing_mode, COALESCE(SUM(total_tokens),0) AS tokens, COUNT(*) AS req
                FROM llm_usage_events
                WHERE actor_id=$1 AND created_at >= NOW() - make_interval(days => $2::int)
                GROUP BY billing_mode
                """,
                owner_id, window,
            )
            top_models = await conn.fetch(
                """
                SELECT model_used, COALESCE(SUM(total_tokens),0) AS tokens, COUNT(*) AS req
                FROM llm_usage_events
                WHERE actor_id=$1 AND created_at >= NOW() - make_interval(days => $2::int)
                GROUP BY model_used ORDER BY tokens DESC LIMIT 5
                """,
                owner_id, window,
            )
            top_domains = await conn.fetch(
                """
                SELECT domain, COALESCE(SUM(total_tokens),0) AS tokens, COUNT(*) AS req
                FROM llm_usage_events
                WHERE actor_id=$1 AND created_at >= NOW() - make_interval(days => $2::int)
                GROUP BY domain ORDER BY tokens DESC LIMIT 5
                """,
                owner_id, window,
            )
        return {
            "account": account,
            "window_days": window,
            "series": [
                {"date": r["d"].isoformat(), "tokens": int(r["tokens"]),
                 "cost_usd": float(r["cost"]), "requests": int(r["req"])}
                for r in series
            ],
            "by_mode": {r["billing_mode"]: {"tokens": int(r["tokens"]), "requests": int(r["req"])} for r in by_mode},
            "top_models": [{"model": r["model_used"], "tokens": int(r["tokens"]), "requests": int(r["req"])} for r in top_models],
            "top_domains": [{"domain": r["domain"], "tokens": int(r["tokens"]), "requests": int(r["req"])} for r in top_domains],
        }

    async def analytics(self, owner_id: str, days: int = 30) -> dict:
        pool = self.pool
        if not pool:
            return {"window_days": days, "by_provider": [], "by_model": [], "by_domain": [], "by_mode": []}
        window = max(1, min(int(days), 180))
        async with pool.acquire() as conn:
            by_provider = await conn.fetch(
                """
                SELECT COALESCE(provider,'-') AS k, COALESCE(SUM(total_tokens),0) AS tokens,
                       COALESCE(SUM(cost_usd),0) AS cost, COUNT(*) AS req
                FROM llm_usage_events
                WHERE actor_id=$1 AND created_at >= NOW() - make_interval(days => $2::int)
                GROUP BY k ORDER BY tokens DESC
                """, owner_id, window,
            )
            by_model = await conn.fetch(
                """
                SELECT COALESCE(model_used,'-') AS k, COALESCE(SUM(total_tokens),0) AS tokens,
                       COALESCE(SUM(cost_usd),0) AS cost, COUNT(*) AS req
                FROM llm_usage_events
                WHERE actor_id=$1 AND created_at >= NOW() - make_interval(days => $2::int)
                GROUP BY k ORDER BY tokens DESC LIMIT 10
                """, owner_id, window,
            )
            by_domain = await conn.fetch(
                """
                SELECT COALESCE(domain,'-') AS k, COALESCE(SUM(total_tokens),0) AS tokens,
                       COALESCE(SUM(cost_usd),0) AS cost, COUNT(*) AS req
                FROM llm_usage_events
                WHERE actor_id=$1 AND created_at >= NOW() - make_interval(days => $2::int)
                GROUP BY k ORDER BY tokens DESC
                """, owner_id, window,
            )
            by_mode = await conn.fetch(
                """
                SELECT billing_mode AS k, COALESCE(SUM(total_tokens),0) AS tokens,
                       COALESCE(SUM(cost_usd),0) AS cost, COUNT(*) AS req
                FROM llm_usage_events
                WHERE actor_id=$1 AND created_at >= NOW() - make_interval(days => $2::int)
                GROUP BY k ORDER BY tokens DESC
                """, owner_id, window,
            )
        def rows(data):
            return [{"key": r["k"], "tokens": int(r["tokens"]), "cost_usd": float(r["cost"]), "requests": int(r["req"])} for r in data]
        return {
            "window_days": window,
            "by_provider": rows(by_provider),
            "by_model": rows(by_model),
            "by_domain": rows(by_domain),
            "by_mode": rows(by_mode),
        }

    async def add_byok(self, owner_id: str, provider: str, kind: str, base_url: str, api_key: str, model_prefix: str) -> dict:
        pool = self.pool
        if not pool:
            raise RuntimeError("Database billing belum siap.")
        if not provider.strip() or not api_key.strip():
            raise ValueError("provider dan api_key wajib diisi.")
        if kind not in ("openai", "anthropic"):
            raise ValueError("kind harus 'openai' atau 'anthropic'.")
        key_id = f"byok_{secrets.token_hex(6)}"
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO byok_keys (key_id, owner_id, provider, kind, base_url, api_key_enc, model_prefix)
                VALUES ($1,$2,$3,$4,$5,$6,$7)
                """,
                key_id, owner_id, provider.strip()[:64], kind, (base_url or "").strip(),
                encrypt_secrets({"api_key": api_key.strip()}), (model_prefix or "").strip()[:64],
            )
        return {"key_id": key_id, "provider": provider.strip(), "kind": kind,
                "base_url": base_url or "", "model_prefix": model_prefix or "",
                "api_key": mask_secret(api_key.strip())}

    async def list_byok(self, owner_id: str) -> list[dict]:
        pool = self.pool
        if not pool:
            return []
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT key_id, provider, kind, base_url, api_key_enc, model_prefix, created_at FROM byok_keys WHERE owner_id=$1 ORDER BY created_at DESC",
                owner_id,
            )
        out = []
        for r in rows:
            secret = decrypt_secrets(r["api_key_enc"]).get("api_key", "")
            out.append({
                "key_id": r["key_id"], "provider": r["provider"], "kind": r["kind"],
                "base_url": r["base_url"] or "", "model_prefix": r["model_prefix"],
                "api_key": mask_secret(secret),
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            })
        return out

    async def delete_byok(self, owner_id: str, key_id: str) -> bool:
        pool = self.pool
        if not pool:
            return False
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "DELETE FROM byok_keys WHERE owner_id=$1 AND key_id=$2 RETURNING key_id", owner_id, key_id
            )
        return bool(row)

    async def resolve_byok(self, owner_id: str, model: str) -> Optional[dict]:
        pool = self.pool
        if not pool:
            return None
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT key_id, provider, kind, base_url, api_key_enc, model_prefix FROM byok_keys WHERE owner_id=$1",
                owner_id,
            )
        entries = [
            {"key_id": r["key_id"], "provider": r["provider"], "kind": r["kind"],
             "base_url": r["base_url"] or "", "model_prefix": r["model_prefix"],
             "api_key": decrypt_secrets(r["api_key_enc"]).get("api_key", "")}
            for r in rows
        ]
        return match_byok(entries, model)