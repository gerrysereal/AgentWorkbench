import hashlib
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

import asyncpg
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from rbac import AuthenticatedActor, DEFAULT_ROLE_LIMITS, ROLE_POLICIES, resolve_env_actor

WIB_TZ = timezone(timedelta(hours=7))
USER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
RoleName = Literal["admin", "dba_ro", "secops", "qa", "viewer"]


class CreateUserRequest(BaseModel):
    user_id: str = Field(..., min_length=2, max_length=32)
    display_name: str = Field(..., min_length=1, max_length=80)
    role: RoleName = "viewer"
    rpm_limit: Optional[int] = Field(default=None, ge=1, le=300)
    daily_token_budget: Optional[int] = Field(default=None, ge=0, le=5000000)


class UpdateUserRequest(BaseModel):
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    role: Optional[RoleName] = None
    rpm_limit: Optional[int] = Field(default=None, ge=1, le=300)
    daily_token_budget: Optional[int] = Field(default=None, ge=0, le=5000000)
    is_active: Optional[bool] = None


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _today_wib() -> str:
    return datetime.now(WIB_TZ).strftime("%Y-%m-%d")


class TenantManager:
    def __init__(self, primary_admin_key: str):
        self.primary_admin_key = primary_admin_key
        self.db_pool: Optional[asyncpg.Pool] = None
        self.redis = None

    def bind(self, db_pool: Optional[asyncpg.Pool], redis_client) -> None:
        self.db_pool = db_pool
        self.redis = redis_client

    async def init_schema(self) -> None:
        if not self.db_pool:
            return
        async with self.db_pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS gateway_users (
                    user_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('admin', 'dba_ro', 'secops', 'qa', 'viewer')),
                    api_key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    rpm_limit INT NOT NULL DEFAULT 15 CHECK (rpm_limit > 0),
                    daily_token_budget INT NOT NULL DEFAULT 50000 CHECK (daily_token_budget >= 0),
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ,
                    last_used_at TIMESTAMPTZ
                )
                """
            )

    def _budget_key(self, user_id: str) -> str:
        return f"budget:tokens:{user_id}:{_today_wib()}"

    async def get_tokens_used_today(self, user_id: str) -> int:
        if not self.redis:
            return 0
        val = await self.redis.get(self._budget_key(user_id))
        return int(val) if val else 0

    async def authenticate(self, x_api_key: Optional[str]) -> AuthenticatedActor:
        key = (x_api_key or "").strip()
        if not key:
            raise HTTPException(status_code=401, detail="Missing Gateway API Key")

        env_actor = resolve_env_actor(key, self.primary_admin_key)
        if env_actor:
            return env_actor

        if not self.db_pool:
            raise HTTPException(status_code=401, detail="Invalid Gateway API Key")

        key_hash = _hash_key(key)
        async with self.db_pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT user_id, display_name, role, rpm_limit, daily_token_budget, is_active
                FROM gateway_users
                WHERE api_key_hash = $1
                """,
                key_hash,
            )
            if not row or not row["is_active"] or row["role"] not in ROLE_POLICIES:
                raise HTTPException(status_code=401, detail="Invalid or inactive Gateway API Key")
            await conn.execute("UPDATE gateway_users SET last_used_at = NOW() WHERE user_id = $1", row["user_id"])

        return AuthenticatedActor(
            user_id=row["user_id"],
            display_name=row["display_name"],
            role=row["role"],
            policy=ROLE_POLICIES[row["role"]],
            rpm_limit=int(row["rpm_limit"]),
            daily_token_budget=int(row["daily_token_budget"]),
            source="db",
        )

    async def enforce_rate_and_budget(self, actor: AuthenticatedActor) -> None:
        if self.redis:
            minute_bucket = int(time.time() // 60)
            rl_key = f"rl:rpm:{actor.user_id}:{minute_bucket}"
            current = await self.redis.incr(rl_key)
            if current == 1:
                await self.redis.expire(rl_key, 70)
            if current > actor.rpm_limit:
                raise HTTPException(
                    status_code=429,
                    detail=f"Rate limit tercapai ({actor.rpm_limit} req/menit). Coba lagi sebentar.",
                )

            if actor.daily_token_budget > 0:
                used = await self.get_tokens_used_today(actor.user_id)
                if used >= actor.daily_token_budget:
                    raise HTTPException(
                        status_code=429,
                        detail=f"Kuota token harian habis ({used:,} / {actor.daily_token_budget:,} tok). Reset pukul 00:00 WIB.",
                    )

    async def record_token_usage(self, actor: AuthenticatedActor, tokens: int) -> dict:
        add = max(0, int(tokens))
        used = 0
        if self.redis:
            bkey = self._budget_key(actor.user_id)
            if add > 0:
                used = int(await self.redis.incrby(bkey, add))
                await self.redis.expire(bkey, 172800)
            else:
                used = await self.get_tokens_used_today(actor.user_id)
        remaining = max(0, actor.daily_token_budget - used) if actor.daily_token_budget > 0 else -1
        return {
            "date": _today_wib(),
            "used": used,
            "budget": actor.daily_token_budget,
            "remaining": remaining,
        }

    async def reserve_tokens(self, actor: AuthenticatedActor, est_tokens: int) -> int:
        """Reservasi token atomic (INCRBY) sebelum run dimulai.

        Mencegah run paralel melewati budget harian. Mengembalikan jumlah yang
        berhasil direservasi (0 bila budget unlimited atau redis tidak tersedia).
        Raise HTTPException 429 bila reservasi melebihi sisa budget; reservasi
        dilepas kembali (DECRBY) sebelum raise.
        """
        if not self.redis or actor.daily_token_budget <= 0:
            return 0
        est = max(0, int(est_tokens))
        if est <= 0:
            return 0
        # Kap reservasi ke sisa budget agar tidak menolak prematur bila estimasi melampaui sisa.
        used_now = await self.get_tokens_used_today(actor.user_id)
        remaining = max(0, actor.daily_token_budget - used_now)
        reserve = min(est, remaining) if remaining > 0 else 0
        if reserve <= 0:
            raise HTTPException(
                status_code=429,
                detail=f"Kuota token harian habis ({used_now:,} / {actor.daily_token_budget:,} tok). Reset pukul 00:00 WIB.",
            )
        bkey = self._budget_key(actor.user_id)
        used = int(await self.redis.incrby(bkey, reserve))
        await self.redis.expire(bkey, 172800)
        if used > actor.daily_token_budget:
            # Lepas reservasi kembali (race antar permintaan paralel).
            await self.redis.decrby(bkey, reserve)
            raise HTTPException(
                status_code=429,
                detail=f"Kuota token harian habis ({used:,} / {actor.daily_token_budget:,} tok). Reset pukul 00:00 WIB.",
            )
        return reserve

    async def settle_tokens(
        self,
        actor: AuthenticatedActor,
        reserved: int,
        actual: Optional[int],
    ) -> dict:
        """Rekonsiliasi reservasi dengan usage aktual. `actual=None` (error tak diketahui)
        mempertahankan reservasi penuh (dianggap terbakar)."""
        if not self.redis:
            return {"date": _today_wib(), "used": 0, "budget": actor.daily_token_budget, "remaining": -1}
        bkey = self._budget_key(actor.user_id)
        if actual is not None:
            diff = max(0, int(actual)) - int(reserved)
            if diff != 0:
                await self.redis.incrby(bkey, diff)  # diff negatif melepas token
                await self.redis.expire(bkey, 172800)
        used = await self.get_tokens_used_today(actor.user_id)
        remaining = max(0, actor.daily_token_budget - used) if actor.daily_token_budget > 0 else -1
        return {
            "date": _today_wib(),
            "used": used,
            "budget": actor.daily_token_budget,
            "remaining": remaining,
        }

    async def get_budget_status(self, actor: AuthenticatedActor) -> dict:
        used = await self.get_tokens_used_today(actor.user_id) if self.redis else 0
        remaining = max(0, actor.daily_token_budget - used) if actor.daily_token_budget > 0 else -1
        return {
            "date": _today_wib(),
            "used": used,
            "budget": actor.daily_token_budget,
            "remaining": remaining,
        }

    def build_router(self) -> APIRouter:
        router = APIRouter()

        @router.get("/v1/me")
        async def get_me(x_api_key: Optional[str] = Header(default=None)):
            actor = await self.authenticate(x_api_key)
            used = await self.get_tokens_used_today(actor.user_id)
            remaining = max(0, actor.daily_token_budget - used) if actor.daily_token_budget > 0 else -1
            return {
                "user_id": actor.user_id,
                "display_name": actor.display_name,
                "role": actor.role,
                "allowed_domains": sorted(actor.policy.allowed_domains),
                "allowed_modes": sorted(actor.policy.allowed_modes),
                "can_ingest_rag": actor.policy.can_ingest_rag,
                "can_view_stats": actor.policy.can_view_stats,
                "can_use_live_mcp": actor.policy.can_use_live_mcp,
                "rpm_limit": actor.rpm_limit,
                "daily_token_budget": actor.daily_token_budget,
                "tokens_used_today": used,
                "tokens_remaining_today": remaining,
                "budget_date": _today_wib(),
            }

        @router.get("/v1/admin/users")
        async def list_users(x_api_key: Optional[str] = Header(default=None)):
            actor = await self.authenticate(x_api_key)
            if actor.role != "admin":
                raise HTTPException(status_code=403, detail="Hanya admin yang dapat mengelola user.")
            if not self.db_pool:
                return {"users": []}
            async with self.db_pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT user_id, display_name, role, key_prefix, rpm_limit, daily_token_budget,
                           is_active, created_at, last_used_at
                    FROM gateway_users
                    ORDER BY created_at DESC
                    """
                )
            users = []
            for r in rows:
                used = await self.get_tokens_used_today(r["user_id"])
                users.append(
                    {
                        "user_id": r["user_id"],
                        "display_name": r["display_name"],
                        "role": r["role"],
                        "key_prefix": r["key_prefix"],
                        "rpm_limit": r["rpm_limit"],
                        "daily_token_budget": r["daily_token_budget"],
                        "tokens_used_today": used,
                        "is_active": r["is_active"],
                        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                        "last_used_at": r["last_used_at"].isoformat() if r["last_used_at"] else None,
                    }
                )
            return {"users": users}

        @router.post("/v1/admin/users")
        async def create_user(req: CreateUserRequest, x_api_key: Optional[str] = Header(default=None)):
            actor = await self.authenticate(x_api_key)
            if actor.role != "admin":
                raise HTTPException(status_code=403, detail="Hanya admin yang dapat membuat user.")
            uid = req.user_id.strip().lower()
            if not USER_ID_RE.match(uid) or uid == "admin":
                raise HTTPException(status_code=400, detail="user_id harus huruf kecil/angka/dash/underscore (2-32 char).")
            if not self.db_pool:
                raise HTTPException(status_code=503, detail="Database belum siap.")

            def_rpm, def_budget = DEFAULT_ROLE_LIMITS[req.role]
            rpm = req.rpm_limit if req.rpm_limit is not None else def_rpm
            budget = req.daily_token_budget if req.daily_token_budget is not None else def_budget
            raw_key = f"agk_{secrets.token_hex(24)}"
            prefix = raw_key[:12]

            try:
                async with self.db_pool.acquire() as conn:
                    await conn.execute(
                        """
                        INSERT INTO gateway_users
                            (user_id, display_name, role, api_key_hash, key_prefix, rpm_limit, daily_token_budget)
                        VALUES ($1, $2, $3, $4, $5, $6, $7)
                        """,
                        uid,
                        req.display_name.strip(),
                        req.role,
                        _hash_key(raw_key),
                        prefix,
                        rpm,
                        budget,
                    )
            except asyncpg.UniqueViolationError:
                raise HTTPException(status_code=409, detail=f"User '{uid}' sudah terdaftar.")

            return {
                "user_id": uid,
                "display_name": req.display_name.strip(),
                "role": req.role,
                "rpm_limit": rpm,
                "daily_token_budget": budget,
                "key_prefix": prefix,
                "api_key": raw_key,
                "warning": "Simpan api_key sekarang. Kunci ini tidak ditampilkan lagi.",
            }

        @router.patch("/v1/admin/users/{user_id}")
        async def update_user(user_id: str, req: UpdateUserRequest, x_api_key: Optional[str] = Header(default=None)):
            actor = await self.authenticate(x_api_key)
            if actor.role != "admin":
                raise HTTPException(status_code=403, detail="Hanya admin yang dapat mengubah user.")
            if not self.db_pool:
                raise HTTPException(status_code=503, detail="Database belum siap.")
            fields, params = [], []
            for col, val in (
                ("display_name", req.display_name),
                ("role", req.role),
                ("rpm_limit", req.rpm_limit),
                ("daily_token_budget", req.daily_token_budget),
                ("is_active", req.is_active),
            ):
                if val is not None:
                    params.append(val)
                    fields.append(f"{col} = ${len(params)}")
            if not fields:
                return {"updated": False}
            params.append(user_id)
            sql = f"UPDATE gateway_users SET {', '.join(fields)}, updated_at = NOW() WHERE user_id = ${len(params)}"
            async with self.db_pool.acquire() as conn:
                res = await conn.execute(sql, *params)
            if res == "UPDATE 0":
                raise HTTPException(status_code=404, detail="User tidak ditemukan.")
            return {"updated": True, "user_id": user_id}

        @router.post("/v1/admin/users/{user_id}/rotate-key")
        async def rotate_user_key(user_id: str, x_api_key: Optional[str] = Header(default=None)):
            actor = await self.authenticate(x_api_key)
            if actor.role != "admin":
                raise HTTPException(status_code=403, detail="Hanya admin yang dapat merotasi token.")
            if not self.db_pool:
                raise HTTPException(status_code=503, detail="Database belum siap.")
            raw_key = f"agk_{secrets.token_hex(24)}"
            prefix = raw_key[:12]
            async with self.db_pool.acquire() as conn:
                res = await conn.execute(
                    "UPDATE gateway_users SET api_key_hash = $1, key_prefix = $2, updated_at = NOW() WHERE user_id = $3",
                    _hash_key(raw_key),
                    prefix,
                    user_id,
                )
            if res == "UPDATE 0":
                raise HTTPException(status_code=404, detail="User tidak ditemukan.")
            return {"user_id": user_id, "key_prefix": prefix, "api_key": raw_key}

        @router.delete("/v1/admin/users/{user_id}")
        async def delete_user(user_id: str, x_api_key: Optional[str] = Header(default=None)):
            actor = await self.authenticate(x_api_key)
            if actor.role != "admin":
                raise HTTPException(status_code=403, detail="Hanya admin yang dapat menghapus user.")
            if not self.db_pool:
                raise HTTPException(status_code=503, detail="Database belum siap.")
            async with self.db_pool.acquire() as conn:
                res = await conn.execute("DELETE FROM gateway_users WHERE user_id = $1", user_id)
            if res == "DELETE 0":
                raise HTTPException(status_code=404, detail="User tidak ditemukan.")
            return {"deleted": True, "user_id": user_id}

        return router
