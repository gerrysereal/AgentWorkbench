"""Smoke test provider & model chain untuk Agent Platform Gateway.

Dipakai untuk memverifikasi kredensial, base URL, dan nama model setiap chain
sebelum diuji lewat Agent Workbench. Jalankan di dalam container::

    docker exec agent-gateway python check_llm.py

Atau hanya cek konfigurasi (tanpa panggil jaringan)::

    docker exec agent-gateway python check_llm.py --dry
"""

from __future__ import annotations

import asyncio
import os
import sys

from pydantic_ai import Agent, UsageLimits

from llm_providers import LLMRegistry, failure_from, provider_kind_of

CHAINS = {
    "router": os.getenv("ROUTER_MODELS", ""),
    "worker": os.getenv("WORKER_MODELS", ""),
    "fast": os.getenv("FAST_MODELS", ""),
    "code": os.getenv("CODE_MODELS", ""),
    "offensive": os.getenv("OFFENSIVE_MODELS", ""),
}

DEFAULTS = {
    "router": ["deepseek-v4-flash", "glm-5.3-flash", "deepseek-v4-pro"],
    "worker": ["deepseek-v4-pro", "deepseek-v4-flash", "glm-5.3-flash"],
    "fast": ["deepseek-v4-flash", "glm-5.3-flash", "deepseek-v4-pro"],
    "code": ["mimo-v2.6-pro", "mimo-v2.6-flash", "deepseek-v4-pro"],
    "offensive": ["deepseek-v4-pro", "deepseek-v4-flash", "glm-5.3-flash"],
}


def _chain(name: str) -> list[str]:
    raw = CHAINS.get(name, "").strip()
    if not raw:
        return DEFAULTS[name]
    items = [x.strip() for x in raw.split(",") if x.strip()]
    return items or DEFAULTS[name]


def _print_providers(registry: LLMRegistry) -> bool:
    info = registry.health()
    print("== Provider terdaftar ==")
    for p in info["providers"]:
        status = "OK" if p["key_configured"] else "BELUM DIISI"
        print(f"  [{status}] {p['name']:<10} kind={p['kind']:<9} base_url={p['base_url']} key={p['api_key']}")
    if not info["ready"]:
        print("\n!! Tidak ada provider dengan API key valid.")
        print("   Isi LLM_API_KEY / ANTHROPIC_API_KEY / LLM_PROVIDERS di .env, lalu:")
        print("   docker compose up -d --force-recreate agent-gateway")
        return False
    return True


async def _test_chain(registry: LLMRegistry, spec: str) -> tuple[bool, str]:
    provider_name, model_name = registry.split_spec(spec)
    provider = registry.get(provider_name)
    if provider is None or not provider.key_configured:
        return False, "provider tidak terdaftar atau key belum diisi"
    if not model_name:
        return False, "nama model kosong"

    model = registry.build(spec)
    agent = Agent(model)
    try:
        result = await agent.run(
            "Balas tepat dengan kata: pong",
            usage_limits=UsageLimits(request_limit=1, total_tokens_limit=2000),
            model_settings={"max_tokens": 24},
        )
        used = getattr(getattr(result, "response", None), "model_name", None) or model_name
        return True, f"jawab: {str(result.output)[:40]!r} (model aktif: {used}, kind={provider_kind_of(model)})"
    except Exception as exc:  # noqa: BLE001 - laporan harus ramah pengguna
        return False, str(failure_from(exc))


async def main() -> int:
    registry = LLMRegistry.from_env()
    dry = "--dry" in sys.argv
    if not _print_providers(registry):
        return 2

    print("\n== Uji chain (1 request per model pertama) ==")
    failures = 0
    for name, specs in {k: _chain(k) for k in CHAINS}.items():
        print(f"\n-- chain {name}: {', '.join(specs)}")
        if dry:
            for spec in specs:
                provider_name, model_name = registry.split_spec(spec)
                provider = registry.get(provider_name)
                ok = bool(provider and provider.key_configured) and bool(model_name)
                print(f"   [{'OK' if ok else 'GAGAL'}] {spec} -> provider={provider_name} kind={provider.kind if provider else '?'}")
                failures += 0 if ok else 1
            continue
        ok, detail = await _test_chain(registry, specs[0])
        print(f"   [{'OK' if ok else 'GAGAL'}] {specs[0]}\n      {detail}")
        if not ok:
            failures += 1

    print("\nHasil:", "SEMUA OK" if failures == 0 else f"{failures} chain gagal")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
