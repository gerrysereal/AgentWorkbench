import json
import logging
import os
import secrets
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException

logger = logging.getLogger("gateway-rbac")


@dataclass(frozen=True)
class RolePolicy:
    name: str
    allowed_domains: frozenset[str]
    allowed_modes: frozenset[str]
    can_ingest_rag: bool
    can_view_stats: bool
    db_meta_only: bool = False
    can_use_live_mcp: bool = False


@dataclass(frozen=True)
class AuthenticatedActor:
    user_id: str
    display_name: str
    role: str
    policy: RolePolicy
    rpm_limit: int
    daily_token_budget: int  # 0 = unlimited
    source: str  # "env_admin" | "env_rbac" | "db"


ROLE_POLICIES: dict[str, RolePolicy] = {
    "admin": RolePolicy(
        name="admin",
        allowed_domains=frozenset({"infra", "devsecops", "database", "code", "office"}),
        allowed_modes=frozenset({"auto", "fast", "deep", "offensive"}),
        can_ingest_rag=True,
        can_view_stats=True,
        db_meta_only=False,
        can_use_live_mcp=True,
    ),
    "dba_ro": RolePolicy(
        name="dba_ro",
        allowed_domains=frozenset({"database", "infra", "office"}),
        allowed_modes=frozenset({"auto", "fast", "deep"}),
        can_ingest_rag=False,
        can_view_stats=True,
        db_meta_only=False,
        can_use_live_mcp=False,
    ),
    "secops": RolePolicy(
        name="secops",
        allowed_domains=frozenset({"devsecops", "code", "infra", "office"}),
        allowed_modes=frozenset({"auto", "fast", "deep", "offensive"}),
        can_ingest_rag=False,
        can_view_stats=True,
        db_meta_only=True,
        can_use_live_mcp=False,
    ),
    "qa": RolePolicy(
        name="qa",
        allowed_domains=frozenset({"code", "database", "devsecops", "infra", "office"}),
        allowed_modes=frozenset({"auto", "fast", "deep", "offensive"}),
        can_ingest_rag=False,
        can_view_stats=False,
        db_meta_only=True,
        can_use_live_mcp=False,
    ),
    "viewer": RolePolicy(
        name="viewer",
        allowed_domains=frozenset({"code", "database", "devsecops", "infra", "office"}),
        allowed_modes=frozenset({"auto", "fast"}),
        can_ingest_rag=False,
        can_view_stats=False,
        db_meta_only=True,
        can_use_live_mcp=False,
    ),
}

DEFAULT_ROLE_LIMITS: dict[str, tuple[int, int]] = {
    "admin": (60, 0),
    "dba_ro": (20, 100000),
    "secops": (20, 100000),
    "qa": (20, 100000),
    "viewer": (15, 50000),
}


def resolve_env_actor(x_api_key: str, primary_admin_key: str) -> Optional[AuthenticatedActor]:
    if not x_api_key:
        return None

    if primary_admin_key and secrets.compare_digest(x_api_key, primary_admin_key):
        rpm, budget = DEFAULT_ROLE_LIMITS["admin"]
        return AuthenticatedActor(
            user_id="admin",
            display_name="Primary Admin",
            role="admin",
            policy=ROLE_POLICIES["admin"],
            rpm_limit=rpm,
            daily_token_budget=budget,
            source="env_admin",
        )

    raw_json = os.getenv("RBAC_KEYS_JSON", "").strip()
    if not raw_json:
        return None

    try:
        parsed = json.loads(raw_json)
    except Exception as e:
        logger.warning("Gagal parse RBAC_KEYS_JSON: %s", e)
        return None

    if not isinstance(parsed, dict):
        return None

    for idx, (candidate_key, meta) in enumerate(parsed.items(), start=1):
        if not candidate_key or not secrets.compare_digest(x_api_key, str(candidate_key)):
            continue
        role_name = meta if isinstance(meta, str) else str(meta.get("role", ""))
        if role_name not in ROLE_POLICIES:
            continue
        def_rpm, def_budget = DEFAULT_ROLE_LIMITS[role_name]
        if isinstance(meta, dict):
            user_id = str(meta.get("user_id") or f"env-{role_name}-{idx}").strip().lower()
            return AuthenticatedActor(
                user_id=user_id,
                display_name=str(meta.get("display_name") or user_id),
                role=role_name,
                policy=ROLE_POLICIES[role_name],
                rpm_limit=int(meta.get("rpm", def_rpm)),
                daily_token_budget=int(meta.get("daily_tokens", def_budget)),
                source="env_rbac",
            )
        return AuthenticatedActor(
            user_id=f"env-{role_name}-{idx}",
            display_name=f"Env {role_name}",
            role=role_name,
            policy=ROLE_POLICIES[role_name],
            rpm_limit=def_rpm,
            daily_token_budget=def_budget,
            source="env_rbac",
        )
    return None


def enforce_domain_and_mode(policy: RolePolicy, domain: str, mode: str) -> None:
    if domain not in policy.allowed_domains:
        raise HTTPException(
            status_code=403,
            detail=f"RBAC ditolak: role '{policy.name}' tidak memiliki akses ke domain '{domain}'.",
        )
    if mode not in policy.allowed_modes:
        raise HTTPException(
            status_code=403,
            detail=f"RBAC ditolak: role '{policy.name}' tidak diizinkan menjalankan mode '{mode}'.",
        )
