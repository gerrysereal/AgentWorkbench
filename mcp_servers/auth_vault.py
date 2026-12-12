import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Optional

import httpx
from cryptography.fernet import Fernet

USER_AGENT = "EngineeringTeam-QA-Scanner/1.2 (+authorized-security-test)"

BLOCKED_AUTH_PATH_FRAGMENTS = (
    "/logout", "/signout", "/sign-out", "/log-out",
    "/delete", "/destroy", "/deactivate", "/remove-account",
    "/billing/cancel", "/revoke",
)

SENSITIVE_HEADER_KEYS = ("authorization", "cookie", "x-api-key")

# Port layanan internal (SSH, DB, cache, docker API) yang diblokir untuk menekan
# risiko SSRF ke layanan yang terekspos pada IP publik target.
BLOCKED_PUBLIC_PORTS = frozenset({
    21, 22, 23, 25, 53, 465, 587, 993, 995,
    1433, 1521, 2375, 2376, 3306, 5432, 6379,
    27017, 27018, 9200, 9300, 11211,
})

logger = logging.getLogger("auth-vault")

_fernet: Optional[Fernet] = None


def _vault_fernet() -> Fernet:
    """Fernet untuk enkripsi kredensial at-rest di dalam memori vault."""
    global _fernet
    if _fernet is None:
        raw = os.getenv("VAULT_ENCRYPTION_KEY", "").strip()
        try:
            _fernet = Fernet(raw.encode("utf-8")) if raw else Fernet(Fernet.generate_key())
        except Exception as e:
            logger.warning("VAULT_ENCRYPTION_KEY tidak valid, memakai key ephemeral: %s", e)
            _fernet = Fernet(Fernet.generate_key())
    return _fernet


def _encrypt_payload(obj: Any) -> str:
    return _vault_fernet().encrypt(json.dumps(obj).encode("utf-8")).decode("utf-8")


def _decrypt_payload(token: str) -> Any:
    return json.loads(_vault_fernet().decrypt(token.encode("utf-8")).decode("utf-8"))


@dataclass
class EphemeralAuthEntry:
    ref: str
    owner_id: str
    allowed_origin: str
    headers_enc: str
    secrets_enc: str
    expires_at: float


_VAULT: dict[str, EphemeralAuthEntry] = {}


def is_ip_public(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private or ip.is_loopback or ip.is_link_local
        or ip.is_multicast or ip.is_reserved or ip.is_unspecified
    )


def validate_public_url(raw_url: str) -> tuple[str, str, int]:
    url = raw_url.strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL harus memakai skema http:// atau https://")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Hostname tidak valid.")
    if host in ("localhost", "ip6-localhost") or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("Target lokal/internal diblokir oleh kebijakan anti-SSRF.")
    if "." not in host and not is_ip_public(host):
        raise ValueError("Hostname internal/single-label diblokir oleh kebijakan anti-SSRF.")

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None
    if ip_literal is not None and not is_ip_public(str(ip_literal)):
        raise ValueError("Target IP langsung menuju alamat non-publik diblokir anti-SSRF.")

    if parsed.username or parsed.password:
        raise ValueError("URL dengan kredensial userinfo (user:pass@host) diblokir anti-SSRF.")

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port in BLOCKED_PUBLIC_PORTS:
        raise ValueError(f"Port {port} diblokir oleh kebijakan anti-SSRF.")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise ValueError(f"DNS lookup gagal untuk '{host}': {e}")

    resolved_ips = {info[4][0] for info in infos if info[4]}
    if not resolved_ips:
        raise ValueError(f"Tidak ada IP yang ter-resolve untuk '{host}'.")
    for ip_str in resolved_ips:
        if not is_ip_public(ip_str):
            raise ValueError(f"Target resolve ke alamat non-publik ({ip_str}); diblokir anti-SSRF.")
    return url, host, port


def extract_origin(url: str) -> str:
    p = urllib.parse.urlparse(url.strip())
    scheme = p.scheme.lower()
    host = (p.hostname or "").lower()
    port = p.port
    default_port = 443 if scheme == "https" else 80
    if port and port != default_port:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def is_blocked_auth_path(url_or_path: str) -> bool:
    path = urllib.parse.urlparse(url_or_path).path.lower()
    return any(frag in path for frag in BLOCKED_AUTH_PATH_FRAGMENTS)


def _purge_expired() -> None:
    now = time.monotonic()
    expired = [k for k, v in _VAULT.items() if v.expires_at <= now]
    for k in expired:
        _VAULT.pop(k, None)


def _parse_header_block(raw_auth: str) -> tuple[dict[str, str], list[str]]:
    raw = (raw_auth or "").strip()
    if not raw:
        raise ValueError("Header autentikasi kosong.")
    headers: dict[str, str] = {}
    secrets_list: list[str] = []

    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            key = k.strip()
            val = v.strip()
            if key.lower() not in SENSITIVE_HEADER_KEYS or not val:
                raise ValueError("Hanya header Authorization, Cookie, atau X-API-Key yang diizinkan.")
            headers[key] = val
            secrets_list.append(val)
            if val.lower().startswith("bearer "):
                secrets_list.append(val[7:].strip())
            elif key.lower() == "cookie":
                for pair in val.split(";"):
                    if "=" in pair:
                        cval = pair.split("=", 1)[1].strip()
                        if len(cval) >= 8:
                            secrets_list.append(cval)
        elif line.lower().startswith("bearer "):
            headers["Authorization"] = line
            secrets_list.append(line)
            secrets_list.append(line[7:].strip())
        else:
            raise ValueError("Format header tidak dikenali. Gunakan 'Cookie: ...' atau 'Authorization: Bearer ...'.")

    if not headers:
        raise ValueError("Tidak ada header autentikasi valid.")
    unique_secrets = sorted({s for s in secrets_list if len(s) >= 8}, key=len, reverse=True)
    return headers, unique_secrets


def store_ephemeral_auth(owner_id: str, target_url: str, auth_header: str, ttl_sec: int = 180) -> dict[str, Any]:
    _purge_expired()
    clean_url, _, _ = validate_public_url(target_url)
    origin = extract_origin(clean_url)
    headers, secret_values = _parse_header_block(auth_header)

    ref = f"cred_{secrets.token_hex(8)}"
    ttl = max(30, min(int(ttl_sec), 300))
    _VAULT[ref] = EphemeralAuthEntry(
        ref=ref,
        owner_id=(owner_id or "").strip(),
        allowed_origin=origin,
        headers_enc=_encrypt_payload(headers),
        secrets_enc=_encrypt_payload(secret_values),
        expires_at=time.monotonic() + ttl,
    )
    return {
        "auth_ref": ref,
        "allowed_origin": origin,
        "header_names": sorted(headers.keys()),
        "expires_in": ttl,
        "cookie_audit": ["Header/Cookie ditempel manual (flag Set-Cookie tidak terlihat dari sisi klien)."],
    }


def _audit_login_set_cookies(resp: httpx.Response) -> list[str]:
    """Audit flag & lifecycle Set-Cookie dari respons login tanpa mengekspos nilainya."""
    report: list[str] = []
    for raw in resp.headers.get_list("set-cookie")[:12]:
        parts = [part.strip() for part in raw.split(";") if part.strip()]
        if not parts or "=" not in parts[0]:
            continue
        name, val = parts[0].split("=", 1)
        name = name.strip()
        val = val.strip()

        flags: list[str] = []
        attrs: list[str] = []
        is_cleared = val == "" or val.lower() in ('""', "deleted")

        for part in parts[1:]:
            pl = part.lower()
            if pl == "httponly":
                flags.append("httponly")
            elif pl == "secure":
                flags.append("secure")
            elif pl.startswith("samesite="):
                flags.append("samesite")
                attrs.append(part)
            elif pl.startswith("max-age="):
                attrs.append(part)
                try:
                    if int(part.split("=", 1)[1].strip()) <= 0:
                        is_cleared = True
                except ValueError:
                    pass
            elif pl.startswith("expires="):
                attrs.append(part)
                if "1970" in pl or "1969" in pl:
                    is_cleared = True
            elif pl.startswith("path=") or pl.startswith("domain="):
                attrs.append(part)

        action = "CLEARED" if is_cleared else "SET"
        missing = [f for f in ("httponly", "secure", "samesite") if f not in flags]
        detail = f"action={action} | flags=[{', '.join(flags) or 'none'}]"
        if attrs:
            detail += f" | attrs=[{', '.join(attrs)}]"
        if missing and not is_cleared:
            detail += f" | MISSING=[{', '.join(missing)}]"
        report.append(f"Cookie `{name}`: {detail}")
    return report

def _find_token_in_json(obj: Any, depth: int = 0) -> str:
    if depth > 4:
        return ""
    if isinstance(obj, dict):
        for key in ("access_token", "accessToken", "token", "jwt", "id_token"):
            val = obj.get(key)
            if isinstance(val, str) and len(val.strip()) >= 12:
                return val.strip()
        for sub_key in ("data", "result", "session", "auth"):
            if sub_key in obj:
                found = _find_token_in_json(obj[sub_key], depth + 1)
                if found:
                    return found
    return ""


async def exchange_login_to_vault(
    owner_id: str,
    login_url: str,
    payload_json: str,
    target_url: str = "",
    ttl_sec: int = 180,
) -> dict[str, Any]:
    """Menukar kredensial login langsung ke target tanpa pernah mengirim password ke LLM."""
    _purge_expired()
    clean_login, _, _ = validate_public_url(login_url)
    login_origin = extract_origin(clean_login)
    pin_origin = extract_origin(validate_public_url(target_url)[0]) if target_url.strip() else login_origin

    if login_origin != pin_origin:
        raise ValueError("AUTH_GUARD: Origin login_url harus sama dengan origin target audit.")

    try:
        body = json.loads(payload_json)
    except Exception:
        raise ValueError("login_payload harus berupa JSON valid (mis. {\"email\":\"...\",\"password\":\"...\"}). ")
    if not isinstance(body, dict) or not body:
        raise ValueError("login_payload harus berupa objek JSON non-kosong.")

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(12.0, connect=6.0),
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    ) as client:
        resp = await client.post(clean_login, json=body, follow_redirects=False)

    # Segera hapus referensi body kredensial dari memori
    body.clear()

    if resp.status_code >= 400:
        raise ValueError(f"Login ke target gagal (HTTP {resp.status_code}). Periksa URL login atau kredensial akun uji.")

    headers: dict[str, str] = {}
    secrets_list: list[str] = []

    if resp.cookies:
        cookie_pairs = [f"{k}={v}" for k, v in resp.cookies.items()]
        if cookie_pairs:
            cookie_str = "; ".join(cookie_pairs)
            headers["Cookie"] = cookie_str
            secrets_list.append(cookie_str)
            for v in resp.cookies.values():
                if len(v) >= 8:
                    secrets_list.append(v)

    try:
        resp_json = resp.json()
        tok = _find_token_in_json(resp_json)
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
            secrets_list.append(tok)
    except Exception:
        pass

    if not headers:
        raise ValueError(
            f"Login mengembalikan HTTP {resp.status_code}, tetapi tidak ditemukan Set-Cookie maupun token JSON."
        )

    ref = f"cred_{secrets.token_hex(8)}"
    ttl = max(30, min(int(ttl_sec), 300))
    unique_secrets = sorted({s for s in secrets_list if len(s) >= 8}, key=len, reverse=True)
    _VAULT[ref] = EphemeralAuthEntry(
        ref=ref,
        owner_id=(owner_id or "").strip(),
        allowed_origin=pin_origin,
        headers_enc=_encrypt_payload(headers),
        secrets_enc=_encrypt_payload(unique_secrets),
        expires_at=time.monotonic() + ttl,
    )
    cookie_audit = _audit_login_set_cookies(resp)
    return {
        "auth_ref": ref,
        "allowed_origin": pin_origin,
        "header_names": sorted(headers.keys()),
        "expires_in": ttl,
        "cookie_audit": cookie_audit or ["Login menggunakan token JSON (tidak menerbitkan Set-Cookie)."],
    }


def resolve_ephemeral_auth(
    auth_ref: str,
    request_url: str,
    owner_id: Optional[str] = None,
) -> tuple[dict[str, str], list[str]]:
    _purge_expired()
    ref = (auth_ref or "").strip()
    if not ref:
        return {}, []
    if not ref.startswith("cred_"):
        raise ValueError("AUTH_GUARD: Kredensial mentah dilarang lewat parameter LLM. Gunakan handle auth_ref (cred_*).")
    entry = _VAULT.get(ref)
    if not entry:
        raise ValueError("AUTH_GUARD: Handle auth_ref tidak valid atau sudah kedaluwarsa/dihapus.")

    owner = (owner_id or "").strip()
    if not owner:
        raise ValueError("AUTH_GUARD: Konteks pemilik (actor) tidak tersedia; akses vault ditolak.")
    if entry.owner_id != owner:
        raise ValueError("AUTH_GUARD: Handle auth_ref dimiliki pengguna lain; akses vault ditolak.")

    req_origin = extract_origin(request_url)
    if req_origin != entry.allowed_origin:
        raise ValueError(
            f"AUTH_GUARD: Origin tidak cocok ({req_origin} != {entry.allowed_origin}). Pengiriman kredensial diblokir."
        )
    if is_blocked_auth_path(request_url):
        raise ValueError("AUTH_GUARD: Path logout/destruktif diblokir saat sesi authenticated aktif.")

    headers = _decrypt_payload(entry.headers_enc)
    secrets_list = _decrypt_payload(entry.secrets_enc)
    if not isinstance(headers, dict):
        headers = {}
    if not isinstance(secrets_list, list):
        secrets_list = []
    return dict(headers), [str(s) for s in secrets_list]


def revoke_ephemeral_auth(auth_ref: str, owner_id: Optional[str] = None) -> bool:
    ref = (auth_ref or "").strip()
    entry = _VAULT.get(ref)
    if not entry:
        return False
    owner = (owner_id or "").strip()
    if owner and entry.owner_id != owner:
        return False
    return _VAULT.pop(ref, None) is not None


def redact_secrets(text: str, secret_values: list[str]) -> str:
    if not text:
        return text
    out = text
    for sec in secret_values:
        if sec and sec in out:
            out = out.replace(sec, "[REDACTED_BY_AUTH_GUARD]")
    # Sensor token JWT tambahan yang mungkin muncul di preview respons
    out = re.sub(
        r"eyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}",
        "[REDACTED_JWT]",
        out,
    )
    return out
