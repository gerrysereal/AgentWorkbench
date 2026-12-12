"""Registry provider LLM multi-key untuk Agent Platform Gateway.

Modul ini memisahkan konfigurasi provider dari `main.py` agar:

1. Setiap provider (OpenAI-compatible maupun Anthropic-compatible) punya
   `base_url` + `api_key` sendiri.
2. Model chain bisa mencampur beberapa provider dalam satu `FallbackModel`,
   mis. ``ROUTER_MODELS=default:deepseek-v4-flash,anthropic:claude-...``.
3. Kegagalan upstream dilaporkan sebagai pesan yang bisa ditindaklanjuti,
   bukan lagi ``All models from FallbackModel failed (3 sub-exceptions)``.

Format spesifikasi model di dalam chain::

    <model>                       -> pakai provider default
    <provider>:<model>            -> pakai provider terdaftar bernama <provider>

Prefix hanya dianggap nama provider bila memang terdaftar, sehingga model id
yang mengandung titik dua (mis. Bedrock ``anthropic.claude-v2:1``) tetap aman.

Konfigurasi environment::

    # Provider default (OpenAI-compatible)
    LLM_BASE_URL=https://api.contoh.com/v1
    LLM_API_KEY=sk-...

    # Provider Anthropic-compatible (native /v1/messages)
    ANTHROPIC_BASE_URL=https://api.contoh-anthropic.com
    ANTHROPIC_API_KEY=sk-ant-...

    # Provider tambahan (JSON array, opsional)
    LLM_PROVIDERS=[{"name":"deepseek","kind":"openai",
                    "base_url":"https://api.deepseek.com","api_key":"sk-..."}]
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Iterable, Optional

import httpx
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

try:  # pydantic-ai >= 1.x memakai nama OpenAIChatModel
    from pydantic_ai.models.openai import OpenAIChatModel as OpenAIModel
except ImportError:  # pragma: no cover - kompatibilitas versi lama
    from pydantic_ai.models.openai import OpenAIModel

logger = logging.getLogger("agent-gateway.providers")

# Prefix provider yang layak dianggap nama provider (bukan bagian nama model,
# mis. id Bedrock 'anthropic.claude-v2:1' yang mengandung titik).
_LOOKS_LIKE_PROVIDER_PREFIX = re.compile(r"^[a-z][a-z0-9_-]*$")

DEFAULT_PROVIDER_NAME = "default"
ANTHROPIC_PROVIDER_NAME = "anthropic"

# Nilai key yang jelas-jelas belum diisi; lebih baik ditolak di awal daripada
# menghabiskan kuota fallback untuk request yang pasti gagal.
_PLACEHOLDER_KEYS = {
    "",
    "dummy",
    "none",
    "null",
    "changeme",
    "change_me",
    "replace_me",
    "your_api_key",
    "your-api-key",
    "sk-changeme",
    "sk-ant-changeme",
    "xxx",
    "todo",
}


class GatewayModelError(RuntimeError):
    """Semua model dalam chain gagal; pesan sudah ramah pengguna."""


class _UnavailableModel(Model):
    """Model placeholder yang gagal dengan pesan konfigurasi yang jelas.

    Dipakai saat provider belum dikonfigurasi, key masih placeholder, atau
    paket SDK provider belum terpasang. Turunan ``ModelAPIError`` supaya
    ``FallbackModel`` tetap mencoba model berikutnya di chain.
    """

    _provider = None

    def __init__(self, spec: str, reason: str) -> None:
        super().__init__()
        self._spec = spec
        self._reason = reason

    @property
    def provider(self):  # type: ignore[override]
        return None

    @property
    def model_name(self) -> str:
        return self._spec or "unavailable"

    @property
    def system(self) -> str:
        return "unavailable"

    def _fail(self) -> None:
        raise ModelAPIError(self.model_name, self._reason)

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:  # pragma: no cover - selalu raise
        self._fail()

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: Any = None,
    ) -> AsyncGenerator[StreamedResponse]:
        self._fail()  # pragma: no cover - selalu raise
        yield  # pragma: no cover


@dataclass(frozen=True)
class ProviderSpec:
    """Definisi satu provider LLM beserta kredensialnya."""

    name: str
    kind: str  # "openai" | "anthropic"
    base_url: str
    api_key: str

    @property
    def key_configured(self) -> bool:
        return not is_placeholder_key(self.api_key)

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "base_url": self.base_url or "(default SDK)",
            "api_key": mask_secret(self.api_key),
            "key_configured": self.key_configured,
        }


def is_placeholder_key(value: Optional[str]) -> bool:
    raw = (value or "").strip()
    if raw.lower() in _PLACEHOLDER_KEYS:
        return True
    lowered = raw.lower()
    return lowered.startswith(("your_", "your-", "change_me", "changeme"))


def mask_secret(value: Optional[str]) -> str:
    raw = (value or "").strip()
    if not raw:
        return "(kosong)"
    if len(raw) <= 8:
        return "***"
    return f"{raw[:4]}...{raw[-4:]}"


class _ProxySanitizingTransport(httpx.AsyncBaseTransport):
    """Menormalisasi respons JSON proxy yang OpenAI-compatible dan menangkap error HTTP 200.

    Sebagian proxy membalas payload error dengan status 200. Pydantic-AI hanya
    melakukan fallback pada error HTTP, sehingga payload tersebut diubah
    menjadi 502 agar model berikutnya di chain tetap dicoba.
    """

    def __init__(self) -> None:
        self._inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        resp = await self._inner.handle_async_request(request)
        ctype = (resp.headers.get("content-type") or "").lower()
        if "text/event-stream" in ctype or "application/json" not in ctype:
            return resp

        raw = await resp.aread()
        clean_headers = [
            (k, v)
            for k, v in resp.headers.raw
            if k.lower() not in (b"content-encoding", b"transfer-encoding", b"content-length")
        ]

        try:
            data = json.loads(raw)
        except Exception:
            clean_headers.append((b"content-length", str(len(raw)).encode()))
            return httpx.Response(status_code=resp.status_code, headers=clean_headers, content=raw, request=request)

        if isinstance(data, dict):
            choices = data.get("choices")
            has_choices = isinstance(choices, list) and len(choices) > 0
            # Proxy mengirim error payload dengan status HTTP 200 -> ubah jadi 502
            # agar FallbackModel bekerja dan pesan aslinya tetap terbaca.
            if resp.status_code == 200 and not has_choices:
                logger.warning("Upstream HTTP 200 tanpa choices: %s", raw[:300])
                clean_headers.append((b"content-length", str(len(raw)).encode()))
                return httpx.Response(status_code=502, headers=clean_headers, content=raw, request=request)

            # Lengkapi field literal wajib ChatCompletion bila dihilangkan/null oleh proxy
            if has_choices:
                if data.get("object") != "chat.completion":
                    data["object"] = "chat.completion"
                if not data.get("id"):
                    data["id"] = f"chatcmpl-proxy-{int(time.time())}"
                if not isinstance(data.get("created"), int):
                    data["created"] = int(time.time())
                if not data.get("model"):
                    data["model"] = "unknown"
                fixed = json.dumps(data, ensure_ascii=False).encode("utf-8")
                clean_headers.append((b"content-length", str(len(fixed)).encode()))
                return httpx.Response(status_code=resp.status_code, headers=clean_headers, content=fixed, request=request)

        clean_headers.append((b"content-length", str(len(raw)).encode()))
        return httpx.Response(status_code=resp.status_code, headers=clean_headers, content=raw, request=request)

    async def aclose(self) -> None:
        await self._inner.aclose()


_http_clients: dict[str, httpx.AsyncClient] = {}


def _openai_http_client() -> httpx.AsyncClient:
    client = _http_clients.get("openai")
    if client is None:
        client = httpx.AsyncClient(
            transport=_ProxySanitizingTransport(),
            timeout=httpx.Timeout(120.0, connect=15.0),
        )
        _http_clients["openai"] = client
    return client


def _anthropic_http_client() -> httpx.AsyncClient:
    client = _http_clients.get("anthropic")
    if client is None:
        # Transport sanitizer khusus format ChatCompletion tidak boleh dipakai
        # untuk Anthropic (/v1/messages) karena payload-nya tidak punya "choices".
        client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0))
        _http_clients["anthropic"] = client
    return client


async def close_http_clients() -> None:
    for name, client in list(_http_clients.items()):
        try:
            await client.aclose()
        except Exception:  # pragma: no cover - best effort saat shutdown
            logger.debug("Gagal menutup HTTP client %s", name, exc_info=True)
        _http_clients.pop(name, None)


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _parse_extra_providers(raw: str) -> list[ProviderSpec]:
    """Parse ``LLM_PROVIDERS`` (JSON array) menjadi daftar ProviderSpec."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.error("LLM_PROVIDERS bukan JSON valid (%s); entri diabaikan", exc)
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        logger.error("LLM_PROVIDERS harus JSON array; entri diabaikan")
        return []

    specs: list[ProviderSpec] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            logger.warning("LLM_PROVIDERS: entri tanpa 'name' dilewati")
            continue
        kind = str(item.get("kind") or "openai").strip().lower()
        if kind not in ("openai", "anthropic"):
            logger.warning("LLM_PROVIDERS: kind '%s' tidak dikenal untuk '%s' (pakai 'openai')", kind, name)
            kind = "openai"
        specs.append(
            ProviderSpec(
                name=name,
                kind=kind,
                base_url=str(item.get("base_url") or "").strip(),
                api_key=str(item.get("api_key") or "").strip(),
            )
        )
    return specs


def load_providers() -> list[ProviderSpec]:
    """Bangun daftar provider dari environment (tanpa melakukan I/O jaringan)."""
    providers: list[ProviderSpec] = []

    default_base = _env("LLM_BASE_URL")
    default_key = _env("LLM_API_KEY")
    if default_base or default_key:
        providers.append(
            ProviderSpec(
                name=DEFAULT_PROVIDER_NAME,
                kind="openai",
                base_url=default_base or "https://api.openai.com/v1",
                api_key=default_key,
            )
        )

    anthropic_base = _env("ANTHROPIC_BASE_URL")
    anthropic_key = _env("ANTHROPIC_API_KEY")
    if anthropic_base or anthropic_key:
        providers.append(
            ProviderSpec(
                name=ANTHROPIC_PROVIDER_NAME,
                kind="anthropic",
                base_url=anthropic_base,
                api_key=anthropic_key,
            )
        )

    providers.extend(_parse_extra_providers(_env("LLM_PROVIDERS")))

    # Buang duplikat nama (entri pertama menang) agar registry deterministik.
    deduped: dict[str, ProviderSpec] = {}
    for spec in providers:
        if spec.name in deduped:
            logger.warning("Provider '%s' dideklarasikan lebih dari sekali; entri pertama dipakai", spec.name)
            continue
        deduped[spec.name] = spec
    return list(deduped.values())


class LLMRegistry:
    """Membangun instance model pydantic-ai dari spesifikasi provider + chain."""

    def __init__(self, providers: Iterable[ProviderSpec], default_name: str = DEFAULT_PROVIDER_NAME) -> None:
        self._providers: dict[str, ProviderSpec] = {p.name: p for p in providers}
        self.default_name = default_name if default_name in self._providers else next(
            iter(self._providers), default_name
        )

    @classmethod
    def from_env(cls) -> "LLMRegistry":
        return cls(load_providers())

    @property
    def providers(self) -> dict[str, ProviderSpec]:
        return dict(self._providers)

    def get(self, name: str) -> Optional[ProviderSpec]:
        return self._providers.get(name)

    def split_spec(self, spec: str) -> tuple[str, str]:
        """Pisahkan ``provider:model`` hanya bila prefix memang provider terdaftar."""
        raw = (spec or "").strip()
        if ":" in raw:
            prefix, rest = raw.split(":", 1)
            if prefix in self._providers:
                return prefix, rest.strip()
            # Prefix polos tanpa '.'/'/' (mis. 'foo', 'openrouter') hampir pasti
            # maksudnya nama provider; jangan diam-diam dikirim sebagai nama model.
            if rest.strip() and _LOOKS_LIKE_PROVIDER_PREFIX.match(prefix):
                return prefix, rest.strip()
        return self.default_name, raw

    def build(self, spec: str) -> Model:
        """Bangun satu model dari spesifikasi chain (tidak pernah raise)."""
        provider_name, model_name = self.split_spec(spec)
        provider = self._providers.get(provider_name)

        if provider is None:
            known = ", ".join(sorted(self._providers)) or "(belum ada)"
            return _UnavailableModel(
                spec,
                (
                    f"Provider '{provider_name}' tidak terdaftar. Provider yang tersedia: {known}. "
                    "Definisikan LLM_BASE_URL/LLM_API_KEY, ANTHROPIC_BASE_URL/ANTHROPIC_API_KEY, "
                    "atau tambahkan entri pada LLM_PROVIDERS."
                ),
            )

        if not provider.key_configured:
            env_hint = {
                DEFAULT_PROVIDER_NAME: "LLM_API_KEY",
                ANTHROPIC_PROVIDER_NAME: "ANTHROPIC_API_KEY",
            }.get(provider.name, f"api_key provider '{provider.name}' di LLM_PROVIDERS")
            return _UnavailableModel(
                spec,
                (
                    f"API key provider '{provider.name}' belum diisi (nilai saat ini: "
                    f"{mask_secret(provider.api_key)}). Set {env_hint} di .env lalu jalankan "
                    "`docker compose up -d --force-recreate agent-gateway`."
                ),
            )

        if not model_name:
            return _UnavailableModel(
                spec, f"Nama model kosong untuk provider '{provider.name}' pada chain '{spec}'."
            )

        if provider.kind == "anthropic":
            return self._build_anthropic(provider, model_name, spec)
        return self._build_openai(provider, model_name, spec)

    def _build_openai(self, provider: ProviderSpec, model_name: str, spec: str) -> Model:
        try:
            oai_provider = OpenAIProvider(
                base_url=provider.base_url or None,
                api_key=provider.api_key,
                http_client=_openai_http_client(),
            )
            model: Model = OpenAIModel(model_name, provider=oai_provider)
        except Exception as exc:  # pragma: no cover - konfigurasi tidak valid
            return _UnavailableModel(spec, f"Gagal membangun model OpenAI-compatible '{spec}': {exc}")
        model._gateway_provider = provider.name  # type: ignore[attr-defined]
        model._gateway_kind = "openai"  # type: ignore[attr-defined]
        return model

    def _build_anthropic(self, provider: ProviderSpec, model_name: str, spec: str) -> Model:
        try:
            from pydantic_ai.models.anthropic import AnthropicModel
            from pydantic_ai.providers.anthropic import AnthropicProvider
        except ImportError:
            return _UnavailableModel(
                spec,
                (
                    "Paket 'anthropic' belum terpasang sehingga provider Anthropic-compatible "
                    "tidak bisa dipakai. Tambahkan extra anthropic pada requirements "
                    '(`pydantic-ai-slim[anthropic]`) lalu rebuild image gateway.'
                ),
            )

        try:
            anthropic_provider = AnthropicProvider(
                base_url=provider.base_url or None,
                api_key=provider.api_key,
                http_client=_anthropic_http_client(),
            )
            model: Model = AnthropicModel(model_name, provider=anthropic_provider)
        except Exception as exc:  # pragma: no cover - konfigurasi tidak valid
            return _UnavailableModel(spec, f"Gagal membangun model Anthropic '{spec}': {exc}")
        model._gateway_provider = provider.name  # type: ignore[attr-defined]
        model._gateway_kind = "anthropic"  # type: ignore[attr-defined]
        return model

    def build_chain(self, specs: list[str]) -> Model:
        """Bangun model chain; lebih dari satu model dibungkus ``FallbackModel``."""
        models = [self.build(spec) for spec in specs]
        if not models:
            return _UnavailableModel(
                "(chain kosong)",
                "Model chain kosong. Isi minimal satu model pada ROUTER_MODELS/WORKER_MODELS/"
                "FAST_MODELS/CODE_MODELS/OFFENSIVE_MODELS.",
            )
        return models[0] if len(models) == 1 else FallbackModel(*models)

    def health(self) -> dict[str, Any]:
        return {
            "default_provider": self.default_name,
            "providers": [p.public() for p in self._providers.values()],
            "ready": any(p.key_configured for p in self._providers.values()),
        }


def provider_kind_of(model: Model) -> str:
    """Kembalikan kind provider dari model (atau model pertama pada FallbackModel)."""
    current: Any = model
    if isinstance(current, FallbackModel):
        current = current.models[0] if current.models else None
    if current is None:
        return "openai"
    return str(getattr(current, "_gateway_kind", "openai"))


def _flatten_errors(exc: BaseException) -> list[BaseException]:
    """Ratifikasi exception group (FallbackExceptionGroup) jadi list datar."""
    if isinstance(exc, BaseExceptionGroup):
        flat: list[BaseException] = []
        for sub in exc.exceptions:
            flat.extend(_flatten_errors(sub))
        return flat
    return [exc]


def _extract_body_message(body: Any) -> str:
    if isinstance(body, dict):
        for key in ("message", "detail", "error"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                nested = value.get("message")
                if isinstance(nested, str) and nested.strip():
                    return nested.strip()
        try:
            return json.dumps(body, ensure_ascii=False)[:240]
        except Exception:  # pragma: no cover
            return str(body)[:240]
    if body:
        return str(body)[:240]
    return ""


def _describe_one(exc: BaseException) -> tuple[str, Optional[int]]:
    """Kembalikan (deskripsi, status_code) untuk satu sub-exception."""
    if isinstance(exc, ModelHTTPError):
        detail = _extract_body_message(exc.body)
        label = exc.model_name or "(tanpa nama)"
        text = f"HTTP {exc.status_code} pada model '{label}'"
        if detail:
            text += f": {detail}"
        return text, exc.status_code

    if isinstance(exc, ModelAPIError):
        label = exc.model_name or "(tanpa nama)"
        return f"model '{label}': {exc.message}", None

    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return f"tidak dapat terhubung ke endpoint provider: {exc}", None
    if isinstance(exc, httpx.TimeoutException):
        return f"timeout saat menunggu respons provider: {exc}", None
    if isinstance(exc, httpx.HTTPError):
        return f"error HTTP client: {exc}", None

    return f"{type(exc).__name__}: {exc}", None


def _hint_for(statuses: list[Optional[int]], messages: list[str]) -> Optional[str]:
    joined = " ".join(messages).lower()
    if any(s in (401, 403) for s in statuses if s is not None):
        return (
            "API key ditolak provider. Periksa LLM_API_KEY / ANTHROPIC_API_KEY (atau api_key pada "
            "LLM_PROVIDERS) lalu jalankan `docker compose up -d --force-recreate agent-gateway`."
        )
    if any(s == 402 for s in statuses if s is not None) or "insufficient_quota" in joined or "out of tokens" in joined:
        return "Kuota/token provider habis. Isi ulang kuota atau arahkan chain ke provider lain."
    if any(s == 404 for s in statuses if s is not None):
        return (
            "Model tidak dikenal oleh provider. Cocokkan nama model pada ROUTER_MODELS/WORKER_MODELS/"
            "FAST_MODELS/CODE_MODELS/OFFENSIVE_MODELS dengan daftar model provider."
        )
    if any(s == 429 for s in statuses if s is not None):
        return "Provider membatasi laju request (rate limit). Coba lagi atau pakai provider lain di chain."
    if any(s is not None and s >= 500 for s in statuses):
        return "Upstream provider sedang bermasalah (5xx). Coba lagi beberapa saat atau pakai provider cadangan."
    if any(k in joined for k in ("belum diisi", "tidak terdaftar", "belum terpasang")):
        return "Konfigurasi provider belum lengkap; lihat detail di atas lalu perbaiki .env."
    if any(k in joined for k in ("terhubung", "timeout")):
        return "Periksa LLM_BASE_URL/ANTHROPIC_BASE_URL dan konektivitas jaringan container gateway."
    return None


def describe_failure(exc: BaseException) -> str:
    """Ubah kegagalan chain menjadi satu pesan yang bisa ditindaklanjuti."""
    flat = _flatten_errors(exc)
    if not flat:
        return f"Semua model gagal tanpa detail error ({type(exc).__name__})."

    lines: list[str] = [f"Semua model pada chain gagal ({len(flat)} percobaan)."]
    statuses: list[Optional[int]] = []
    messages: list[str] = []
    for idx, sub in enumerate(flat, start=1):
        text, status = _describe_one(sub)
        statuses.append(status)
        messages.append(text)
        lines.append(f"  [{idx}/{len(flat)}] {text}")

    hint = _hint_for(statuses, messages)
    if hint:
        lines.append(f"Penyebab paling mungkin: {hint}")
    return "\n".join(lines)


def failure_from(exc: BaseException) -> GatewayModelError:
    """Bungkus exception mentah menjadi GatewayModelError siap tampil ke UI."""
    if isinstance(exc, GatewayModelError):
        return exc
    return GatewayModelError(describe_failure(exc))