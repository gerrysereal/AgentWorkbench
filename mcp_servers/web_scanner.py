import asyncio
import hashlib
import json
import logging
import os
import re
import socket
import ssl
import subprocess
import urllib.parse
import uuid
from datetime import datetime, timezone
from typing import Optional

import httpx

from auth_vault import (
    SENSITIVE_HEADER_KEYS,
    USER_AGENT,
    extract_origin,
    is_blocked_auth_path,
    redact_secrets,
    resolve_ephemeral_auth,
    validate_public_url,
)
from exec_policy import ExecutionDenied, popen_command

logger = logging.getLogger(__name__)

NUCLEI_TEMPLATES_DIR = os.getenv("NUCLEI_TEMPLATES_DIR", "/opt/nuclei-templates")

SENSITIVE_PATHS = [
    "/.env", "/.git/HEAD", "/.git/config", "/robots.txt", "/sitemap.xml",
    "/.well-known/security.txt", "/swagger.json", "/openapi.json", "/v3/api-docs",
    "/api-docs", "/graphql", "/actuator/health", "/actuator/env", "/phpinfo.php",
    "/server-status", "/api/health", "/api/v1/health", "/admin", "/login",
]

SECURITY_HEADERS = [
    "strict-transport-security", "content-security-policy", "x-frame-options",
    "x-content-type-options", "referrer-policy", "permissions-policy",
    "cross-origin-opener-policy", "cross-origin-resource-policy",
]

ERROR_SIGNATURES = [
    "SQLSTATE", "PG::SyntaxError", "psycopg2", "asyncpg", "PDOException",
    "MySQLSyntaxErrorException", "You have an error in your SQL syntax",
    "ORA-009", "SQLite3::SQLException", "Traceback (most recent call last)",
    "ReferenceError:", "TypeError:", "SyntaxError:",
]

JS_SECRET_PATTERNS = [
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Google API Key", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
    ("Stripe Live Key", re.compile(r"sk_live_[0-9a-zA-Z]{20,}")),
    ("JWT Token", re.compile(r"eyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}")),
    ("Private Key Header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("Supabase/Firebase URL", re.compile(r"https://[a-z0-9-]+\.(?:supabase\.co|firebaseio\.com)")),
]

API_ROUTE_RE = re.compile(
    r"""["'`](/api/[A-Za-z0-9_./{}:-]{1,90}|/v[1-3]/[A-Za-z0-9_./{}:-]{1,90}|/graphql[A-Za-z0-9_./-]{0,40}|/auth/[A-Za-z0-9_./-]{1,60})["'`]"""
)
FORM_RE = re.compile(r"<form\b([^>]*)>(.*?)</form>", re.IGNORECASE | re.DOTALL)
INPUT_RE = re.compile(r"<input\b([^>]*)>", re.IGNORECASE)
ASSET_JS_RE = re.compile(
    r"""(?:src|href)=["']([^"']+\.(?:js|mjs)(?:\?[^"']*)?)["']""",
    re.IGNORECASE,
)


def _strip_sensitive_headers(hdrs: Optional[dict[str, str]]) -> dict[str, str]:
    if not hdrs:
        return {}
    return {k: v for k, v in hdrs.items() if k.lower() not in SENSITIVE_HEADER_KEYS}


async def _safe_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: Optional[dict[str, str]] = None,
    max_redirects: int = 4,
) -> tuple[httpx.Response, list[str]]:
    chain: list[str] = []
    cur_url = url
    start_origin = extract_origin(url)
    cur_headers = dict(headers) if headers else {}

    for _ in range(max_redirects + 1):
        validate_public_url(cur_url)
        if extract_origin(cur_url) != start_origin:
            cur_headers = _strip_sensitive_headers(cur_headers)
        resp = await client.request(method, cur_url, headers=cur_headers or None, follow_redirects=False)
        chain.append(f"{resp.status_code} {cur_url}")
        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
            cur_url = urllib.parse.urljoin(cur_url, resp.headers["location"])
            continue
        return resp, chain
    return resp, chain


def _inspect_tls_sync(host: str, port: int) -> str:
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=5.0) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                proto = ssock.version() or "unknown"
                cipher = ssock.cipher()[0] if ssock.cipher() else "unknown"
                cert = ssock.getpeercert() or {}
                not_after = cert.get("notAfter")
                exp_info = "unknown"
                if not_after:
                    dt = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
                    days = (dt - datetime.now(timezone.utc)).days
                    exp_info = f"{dt.strftime('%Y-%m-%d')} ({days} hari lagi)"
                issuer_parts = dict(x[0] for x in cert.get("issuer", [])) if cert.get("issuer") else {}
                issuer = issuer_parts.get("organizationName") or issuer_parts.get("commonName") or "unknown"
                return f"TLS={proto}, Cipher={cipher}, Issuer={issuer}, Checked={datetime.now(timezone.utc).strftime('%Y-%m-%d')}, Expiry={exp_info}"
    except Exception as e:
        return f"TLS check gagal: {e}"


def _analyze_csp(csp_raw: str) -> list[str]:
    if not csp_raw:
        return ["Header Content-Security-Policy tidak ditemukan."]
    directives: dict[str, str] = {}
    for part in csp_raw.split(";"):
        tokens = part.strip().split()
        if tokens:
            directives[tokens[0].lower()] = " ".join(tokens[1:])

    weaknesses: list[str] = []
    script_src = directives.get("script-src") or directives.get("default-src", "")
    style_src = directives.get("style-src") or directives.get("default-src", "")

    if "'unsafe-inline'" in script_src:
        weaknesses.append("`script-src` mengizinkan `'unsafe-inline'` (risiko eksekusi XSS inline).")
    if "'unsafe-eval'" in script_src:
        weaknesses.append("`script-src` mengizinkan `'unsafe-eval'` (risiko eval/Function injection).")
    if re.search(r"(^|\s)\*(\s|$)", script_src):
        weaknesses.append("`script-src` menggunakan wildcard `*` (terlalu permisif).")
    if "data:" in script_src:
        weaknesses.append("`script-src` mengizinkan skema `data:` (potensi CSP bypass).")
    if "'unsafe-inline'" in style_src:
        weaknesses.append("`style-src` mengizinkan `'unsafe-inline'`.")
    if "object-src" not in directives and "'none'" not in directives.get("default-src", ""):
        weaknesses.append("Directive `object-src 'none'` tidak didefinisikan.")
    if "base-uri" not in directives:
        weaknesses.append("Directive `base-uri` tidak didefinisikan (potensi base-tag hijacking).")
    if "frame-ancestors" not in directives:
        weaknesses.append("Directive `frame-ancestors` tidak didefinisikan di CSP.")

    return weaknesses or ["Tidak ditemukan kelemahan CSP dasar yang mencolok."]


def _audit_cookies(resp: httpx.Response) -> list[str]:
    issues: list[str] = []
    for raw in resp.headers.get_list("set-cookie")[:10]:
        name = raw.split("=", 1)[0].strip()
        lower = raw.lower()
        missing = []
        if "httponly" not in lower:
            missing.append("HttpOnly")
        if "secure" not in lower:
            missing.append("Secure")
        if "samesite" not in lower:
            missing.append("SameSite")
        if missing:
            issues.append(f"Cookie `{name}` kurang flag: {', '.join(missing)}")
    return issues


def _extract_forms(html: str) -> list[str]:
    out: list[str] = []
    for attrs, body in FORM_RE.findall(html)[:8]:
        m_act = re.search(r"""action=["']([^"']*)["']""", attrs, re.IGNORECASE)
        m_met = re.search(r"""method=["']([^"']*)["']""", attrs, re.IGNORECASE)
        action = m_act.group(1) if m_act else "(self)"
        method = (m_met.group(1) if m_met else "GET").upper()
        inputs = []
        has_csrf = False
        for in_attr in INPUT_RE.findall(body)[:12]:
            nm = re.search(r"""name=["']([^"']+)["']""", in_attr, re.IGNORECASE)
            if nm:
                name_val = nm.group(1)
                inputs.append(name_val)
                if "csrf" in name_val.lower() or "token" in name_val.lower():
                    has_csrf = True
        out.append(f"{method} {action} inputs={inputs[:8]} ({'csrf=yes' if has_csrf else 'csrf=NO'})")
    return out


async def audit_web_target_async(target_url: str, auth_ref: str = "", owner_id: str = "") -> str:
    try:
        clean_url, host, port = validate_public_url(target_url)
        auth_headers, secret_values = resolve_ephemeral_auth(auth_ref, clean_url, owner_id=owner_id)
    except ValueError as e:
        return f"Target/Auth ditolak: {e}"

    timeout = httpx.Timeout(8.0, connect=5.0)
    anon_headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/json,*/*;q=0.8"}
    req_headers = {**anon_headers, **auth_headers}

    async with httpx.AsyncClient(timeout=timeout, verify=True, headers=anon_headers) as client:
        try:
            resp, chain = await _safe_request(client, "GET", clean_url, headers=req_headers)
        except Exception as e:
            return f"Gagal menghubungi target `{clean_url}`: {e}"

        final_url = str(resp.url)
        final_parsed = urllib.parse.urlparse(final_url)
        origin = f"{final_parsed.scheme}://{final_parsed.netloc}"

        tls_line = (
            await asyncio.to_thread(_inspect_tls_sync, final_parsed.hostname or host, final_parsed.port or 443)
            if final_parsed.scheme == "https"
            else "HTTP plaintext (tanpa TLS)"
        )

        h_lower = {k.lower(): v for k, v in resp.headers.items()}
        missing_headers = [h for h in SECURITY_HEADERS if h not in h_lower]
        present_headers = {h: h_lower[h][:260] for h in SECURITY_HEADERS if h in h_lower}
        csp_raw = h_lower.get("content-security-policy", "")
        csp_analysis = _analyze_csp(csp_raw)
        server_fp = {
            k: h_lower[k]
            for k in ("server", "x-powered-by", "via", "x-aspnet-version", "cf-ray", "x-nextjs-cache", "x-vercel-id")
            if k in h_lower
        }
        cookie_issues = _audit_cookies(resp)

        cors_findings: list[str] = []
        for test_origin in ("https://evil.example.invalid", "null"):
            try:
                c_resp = await client.get(final_url, headers={**req_headers, "Origin": test_origin}, follow_redirects=False)
                acao = c_resp.headers.get("access-control-allow-origin", "")
                acac = c_resp.headers.get("access-control-allow-credentials", "")
                if acao == test_origin or (acao == "*" and acac.lower() == "true"):
                    cors_findings.append(f"Origin `{test_origin}` -> ACAO=`{acao}`, ACAC=`{acac or 'none'}`")
            except Exception:
                pass

        rand_path = f"/__qa_notfound_{uuid.uuid4().hex[:10]}"
        soft404_status = 404
        soft404_hash = ""
        soft404_len = -1
        try:
            nf_resp = await client.get(origin + rand_path, follow_redirects=False)
            soft404_status = nf_resp.status_code
            soft404_len = len(nf_resp.content)
            soft404_hash = hashlib.sha256(nf_resp.content[:2048]).hexdigest()
        except Exception:
            pass

        sem = asyncio.Semaphore(6)
        path_hits: list[str] = []

        async def _probe_path(path: str):
            async with sem:
                try:
                    p_resp = await client.get(origin + path, headers=req_headers, follow_redirects=False)
                    if p_resp.status_code in (404, 410, 400, 502, 503):
                        return
                    body_hash = hashlib.sha256(p_resp.content[:2048]).hexdigest()
                    if (
                        p_resp.status_code == soft404_status
                        and soft404_status == 200
                        and (body_hash == soft404_hash or abs(len(p_resp.content) - soft404_len) < 40)
                    ):
                        return
                    ctype = p_resp.headers.get("content-type", "").split(";")[0]
                    snippet = ""
                    if p_resp.status_code == 200 and path in ("/.env", "/.git/HEAD", "/.git/config", "/robots.txt", "/sitemap.xml", "/actuator/env", "/api/health"):
                        snippet = " | snippet: " + re.sub(r"\s+", " ", p_resp.text[:160]).strip()
                    path_hits.append(f"`{path}` -> HTTP {p_resp.status_code} ({ctype or 'n/a'}, {len(p_resp.content)}B){snippet}")
                except Exception:
                    return

        await asyncio.gather(*[_probe_path(p) for p in SENSITIVE_PATHS])

        html_text = resp.text[:200000] if "html" in h_lower.get("content-type", "").lower() else ""
        forms = _extract_forms(html_text) if html_text else []
        api_routes = set(API_ROUTE_RE.findall(html_text))
        js_secrets: list[str] = []

        for label, pat in JS_SECRET_PATTERNS:
            if pat.search(html_text):
                js_secrets.append(f"{label} di HTML utama")

        seen_js: set[str] = set()
        js_candidates: list[str] = []
        for src_val in ASSET_JS_RE.findall(html_text):
            js_url = urllib.parse.urljoin(final_url, src_val)
            if urllib.parse.urlparse(js_url).netloc == final_parsed.netloc and js_url not in seen_js:
                seen_js.add(js_url)
                js_candidates.append(js_url)
            if len(js_candidates) >= 10:
                break

        checked_js = 0

        async def _inspect_js(js_url: str):
            nonlocal checked_js
            async with sem:
                try:
                    validate_public_url(js_url)
                    j_resp = await client.get(js_url, follow_redirects=False)
                    if j_resp.status_code == 200 and len(j_resp.content) <= 500_000:
                        checked_js += 1
                        j_txt = j_resp.text
                        api_routes.update(API_ROUTE_RE.findall(j_txt))
                        rel_js = urllib.parse.urlparse(js_url).path
                        for label, pat in JS_SECRET_PATTERNS:
                            if pat.search(j_txt):
                                js_secrets.append(f"{label} di `{rel_js}`")
                except Exception:
                    return

        await asyncio.gather(*[_inspect_js(u) for u in js_candidates])

        # Auto-probe non-destruktif (skip path logout/destruktif jika sesi authenticated aktif)
        probed_apis: list[str] = []
        clean_api_candidates = [
            r for r in sorted(api_routes)
            if "{" not in r
            and ":" not in r
            and not r.endswith((".js", ".css", ".png", ".svg"))
            and not (auth_headers and is_blocked_auth_path(r))
        ][:8]

        async def _probe_api_route(route: str):
            async with sem:
                candidates = [route]
                if not route.startswith("/api/"):
                    candidates.append("/api" + route)
                for idx, cand in enumerate(candidates):
                    try:
                        a_resp = await client.get(origin + cand, headers=req_headers, follow_redirects=False)
                        ctype = a_resp.headers.get("content-type", "").split(";")[0]
                        is_spa_miss = a_resp.status_code == 404 or "html" in ctype.lower()
                        if idx == 0 and is_spa_miss and len(candidates) > 1:
                            continue
                        allow = a_resp.headers.get("allow", "")
                        body_preview = re.sub(r"\s+", " ", a_resp.text[:140]).strip() if "json" in ctype.lower() else ""
                        diff_note = ""
                        if auth_headers:
                            u_resp = await client.get(origin + cand, headers=anon_headers, follow_redirects=False)
                            diff_note = f" | Auth={a_resp.status_code} ({len(a_resp.content)}B) vs Anon={u_resp.status_code} ({len(u_resp.content)}B)"
                        extra = f" | preview: `{body_preview}`" if body_preview else ""
                        if allow:
                            extra += f" | Allow: `{allow}`"
                        probed_apis.append(
                            f"`GET {cand}` -> HTTP {a_resp.status_code} ({ctype or 'n/a'}, {len(a_resp.content)}B){diff_note}{extra}"
                        )
                        break
                    except Exception:
                        continue

        if clean_api_candidates:
            await asyncio.gather(*[_probe_api_route(r) for r in clean_api_candidates])

    auth_summary = (
        f"Authenticated via Ephemeral Guard (`{auth_ref}`, origin-pinned, anti-logout aktif)"
        if auth_headers
        else "Unauthenticated (publik)"
    )

    lines = [
        f"### Web Security Audit: `{final_url}`",
        f"- **Auth Context:** {auth_summary}",
        f"- **Redirect/Status:** {' -> '.join(chain)}",
        f"- **TLS:** {tls_line}",
        f"- **Fingerprint:** {json.dumps(server_fp) if server_fp else 'minimal'}",
        f"- **Missing Security Headers ({len(missing_headers)}):** {', '.join(missing_headers) or 'tidak ada'}",
        f"- **Present Security Headers:** {json.dumps(present_headers) if present_headers else 'tidak ada'}",
        f"- **CSP Raw:** `{csp_raw[:420] or 'tidak ada'}`",
        f"- **CSP Analysis:** {'; '.join(csp_analysis)}",
        f"- **Cookie Issues:** {'; '.join(cookie_issues) if cookie_issues else 'tidak ada'}",
        f"- **CORS Misconfig Probe:** {'; '.join(cors_findings) if cors_findings else 'aman'}",
        "",
        "#### Sensitive Path & Endpoint Discovery",
        *(["- " + h for h in path_hits[:20]] if path_hits else ["- Tidak ada path sensitif terbuka yang lolos filter soft-404."]),
        "",
        f"#### Attack Surface (JS bundles diperiksa: {checked_js}/{len(js_candidates)})",
        f"- **Forms:** {'; '.join(forms) if forms else 'tidak ada form HTML'}",
        f"- **API Routes ({len(api_routes)}):** {', '.join(sorted(api_routes)[:25]) if api_routes else 'tidak ditemukan'}",
        f"- **Client-Side Secrets/Endpoints:** {'; '.join(js_secrets[:10]) if js_secrets else 'tidak terdeteksi'}",
        "",
        "#### Non-Destructive API Route Probing",
        *(["- " + p for p in probed_apis] if probed_apis else ["- Tidak ada endpoint API statis yang di-probe."]),
    ]
    return redact_secrets("\n".join(lines)[:6800], secret_values)


def _probe_error(check: str, exc: Exception) -> str:
    """Report exception types, not messages that may contain URLs or secrets."""
    types = []
    current: BaseException | None = exc
    while current is not None and len(types) < 4:
        types.append(type(current).__name__)
        current = current.__cause__ or current.__context__
    error_type = " <- ".join(types)
    logger.warning("MCP endpoint probe failed: check=%s error_type=%s", check, error_type)
    return f"error ({error_type}; HTTP status unavailable)"


async def probe_web_endpoint_async(
    target_url: str,
    method: str = "GET",
    checks: str = "methods,cors,reflection,headers,authz",
    auth_ref: str = "",
    owner_id: str = "",
) -> str:
    try:
        clean_url, _, _ = validate_public_url(target_url)
        auth_headers, secret_values = resolve_ephemeral_auth(auth_ref, clean_url, owner_id=owner_id)
    except ValueError as e:
        return f"Target/Auth ditolak: {e}"

    clean_method = method.strip().upper()
    if clean_method not in ("GET", "HEAD", "OPTIONS"):
        clean_method = "GET"
    wanted = {c.strip().lower() for c in checks.split(",") if c.strip()}
    results: list[str] = [f"### Active Endpoint Probe: `{clean_url}`"]

    anon_headers = {"User-Agent": USER_AGENT}
    req_headers = {**anon_headers, **auth_headers}

    async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=5.0), headers=anon_headers) as client:
        if "authz" in wanted and auth_headers:
            try:
                r_auth = await client.request(clean_method, clean_url, headers=req_headers, follow_redirects=False)
                r_anon = await client.request(clean_method, clean_url, headers=anon_headers, follow_redirects=False)
                a_prev = re.sub(r"\s+", " ", r_auth.text[:140]).strip()
                u_prev = re.sub(r"\s+", " ", r_anon.text[:140]).strip()
                results.append(
                    f"- **AuthZ Differential Check:** Auth={r_auth.status_code} ({len(r_auth.content)}B) vs "
                    f"Anon={r_anon.status_code} ({len(r_anon.content)}B) | "
                    f"Auth preview: `{a_prev}` | Anon preview: `{u_prev}`"
                )
                parsed_u = urllib.parse.urlparse(clean_url)
                a_ctype = r_auth.headers.get("content-type", "").lower()
                if (r_auth.status_code == 404 or "html" in a_ctype) and parsed_u.path and not parsed_u.path.startswith("/api/"):
                    api_url = urllib.parse.urlunparse(parsed_u._replace(path="/api" + parsed_u.path))
                    ra2 = await client.request(clean_method, api_url, headers=req_headers, follow_redirects=False)
                    ru2 = await client.request(clean_method, api_url, headers=anon_headers, follow_redirects=False)
                    a2_prev = re.sub(r"\s+", " ", ra2.text[:160]).strip()
                    u2_prev = re.sub(r"\s+", " ", ru2.text[:160]).strip()
                    results.append(
                        f"- **AuthZ Fallback (`{api_url}`):** Auth={ra2.status_code} ({len(ra2.content)}B) vs "
                        f"Anon={ru2.status_code} ({len(ru2.content)}B) | "
                        f"Auth preview: `{a2_prev}` | Anon preview: `{u2_prev}`"
                    )
            except Exception as e:
                results.append(f"- **AuthZ Differential Check:** {_probe_error('authz', e)}")

        if "methods" in wanted:
            try:
                opt = await client.request("OPTIONS", clean_url, headers=req_headers, follow_redirects=False)
                allow = opt.headers.get("allow") or opt.headers.get("access-control-allow-methods") or "n/a"
                trc = await client.request("TRACE", clean_url, headers=anon_headers, follow_redirects=False)
                results.append(f"- **HTTP Methods:** OPTIONS={opt.status_code} (Allow: `{allow}`), TRACE={trc.status_code}")
            except Exception as e:
                results.append(f"- **HTTP Methods:** {_probe_error('methods', e)}")

        if "cors" in wanted:
            cors_hits = []
            cors_errors = []
            for org in ("https://evil.example.invalid", "null"):
                try:
                    r = await client.request(clean_method, clean_url, headers={**req_headers, "Origin": org}, follow_redirects=False)
                    acao = r.headers.get("access-control-allow-origin")
                    acac = r.headers.get("access-control-allow-credentials")
                    if acao:
                        cors_hits.append(f"Origin={org} => ACAO=`{acao}` ACAC=`{acac}`")
                except Exception as e:
                    cors_errors.append(_probe_error("cors", e))
            if cors_errors:
                observed = "; ".join(cors_hits) if cors_hits else "tidak ada hit teramati"
                results.append(f"- **CORS Probe:** incomplete ({len(cors_errors)} request gagal): {observed}; {'; '.join(cors_errors)}")
            else:
                results.append(f"- **CORS Probe:** {'; '.join(cors_hits) if cors_hits else 'tidak ada header ACAO pada Origin asing'}")

        if "headers" in wanted:
            try:
                r = await client.get(clean_url, headers={**req_headers, "X-Forwarded-Host": "evil-host.example.invalid"}, follow_redirects=False)
                reflected_host = "evil-host.example.invalid" in (r.text[:30000] + str(r.headers.get("location", "")))
                cache_ctrl = r.headers.get("cache-control", "none")
                vary = r.headers.get("vary", "none")
                results.append(
                    f"- **Header/Cache Probe:** HTTP status={r.status_code}, X-Forwarded-Host reflected={'YA' if reflected_host else 'tidak'}, Cache-Control=`{cache_ctrl}`, Vary=`{vary}`"
                )
            except Exception as e:
                results.append(f"- **Header/Cache Probe:** {_probe_error('headers', e)}")

        if "reflection" in wanted:
            canary = "qaprb83x"
            probe_val = f"{canary}\"'<>"
            parsed = urllib.parse.urlparse(clean_url)
            q = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if q:
                for k in list(q.keys())[:3]:
                    q[k] = [probe_val]
            else:
                q["q"] = [probe_val]
            probe_url = urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(q, doseq=True)))
            try:
                r = await client.get(probe_url, headers=req_headers, follow_redirects=False)
                body = r.text[:80000]
                raw_reflected = probe_val in body
                canary_only = canary in body
                err_hits = [sig for sig in ERROR_SIGNATURES if sig.lower() in body.lower()]
                results.append(
                    f"- **Input Reflection & Error Probe:** status={r.status_code}, "
                    f"unescaped_reflection={'YA' if raw_reflected else ('partial/escaped' if canary_only else 'tidak')}, "
                    f"error_disclosure={err_hits if err_hits else 'tidak ada'}"
                )
            except Exception as e:
                results.append(f"- **Input Reflection & Error Probe:** {_probe_error('reflection', e)}")

    return redact_secrets("\n".join(results)[:3400], secret_values)


def _run_nuclei_sync(target_url: str, profile: str) -> str:
    prof = profile.strip().lower()
    profiles = {
        "quick": {
            "paths": [
                "http/misconfiguration/cors",
                "http/misconfiguration/http-missing-security-headers.yaml",
                "http/exposures/configs",
                "http/exposures/files",
                "ssl",
            ],
            "fallback_tags": "cors,headers,ssl,exposure",
            "severity": "low,medium,high,critical",
        },
        "api": {
            "paths": [
                "http/exposures/apis",
                "http/exposures/tokens",
                "http/misconfiguration/cors",
                "http/misconfiguration/graphql",
            ],
            "fallback_tags": "api,swagger,graphql,token,cors",
            "severity": "info,low,medium,high,critical",
        },
        "cve": {
            "paths": ["http/cves/2024", "http/cves/2025", "http/cves/2026"],
            "fallback_tags": "cve",
            "severity": "high,critical",
        },
    }
    cfg = profiles.get(prof, profiles["quick"])

    cmd = [
        "nuclei", "-u", target_url,
        "-severity", cfg["severity"],
        "-etags", "dos,fuzz,intrusive,headless,brute-force,slow",
        "-c", "20", "-bs", "15", "-rl", "60",
        "-timeout", "4", "-retries", "1", "-mhe", "10",
        "-ni", "-silent", "-nc", "-jsonl",
    ]

    added_paths = False
    if os.path.isdir(NUCLEI_TEMPLATES_DIR):
        for rel in cfg["paths"]:
            full = os.path.join(NUCLEI_TEMPLATES_DIR, rel)
            if os.path.exists(full):
                cmd.extend(["-t", full])
                added_paths = True
        if not added_paths:
            cmd.extend(["-t", NUCLEI_TEMPLATES_DIR, "-type", "http,ssl", "-tags", cfg["fallback_tags"]])
    else:
        cmd.extend(["-type", "http,ssl", "-tags", cfg["fallback_tags"]])

    timed_out = False
    raw_out = ""
    try:
        proc = popen_command(cmd)
        try:
            out_bytes, _ = proc.communicate(timeout=45)
            raw_out = (out_bytes or b"").decode("utf-8", errors="ignore")
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            proc.kill()
            rem_out, _ = proc.communicate()
            partial = (exc.output or b"") + (rem_out or b"")
            raw_out = partial.decode("utf-8", errors="ignore")
    except ExecutionDenied as e:
        return f"Eksekusi Nuclei ditolak (exec-policy): {e}"
    except FileNotFoundError:
        return "Binary `nuclei` tidak terpasang."
    except Exception as e:
        return f"Gagal menjalankan Nuclei: {e}"

    findings: list[tuple[int, str]] = []
    seen: set[tuple[str, str]] = set()
    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}

    for line in raw_out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        tid = str(item.get("template-id") or "unknown")
        info = item.get("info") or {}
        name = str(info.get("name") or tid)
        sev = str(info.get("severity") or "info").lower()
        matched = str(item.get("matched-at") or item.get("host") or target_url)
        key = (tid, matched)
        if key in seen:
            continue
        seen.add(key)
        findings.append((sev_rank.get(sev, 9), f"- [{sev.upper()}] `{tid}` — {name} @ `{matched}`"))

    findings.sort(key=lambda x: x[0])
    note = " (partial — mencapai batas 45s)" if timed_out else ""
    if not findings:
        return f"### Nuclei Scan (`{prof}`{note}): `{target_url}`\nTidak ada temuan pada `{cfg['severity']}`."
    return f"### Nuclei Scan (`{prof}`{note}): `{target_url}` ({len(findings)} temuan)\n" + "\n".join(row for _, row in findings[:30])


async def run_nuclei_scan_async(target_url: str, profile: str = "quick") -> str:
    try:
        clean_url, _, _ = validate_public_url(target_url)
    except ValueError as e:
        return f"Target ditolak: {e}"
    return await asyncio.to_thread(_run_nuclei_sync, clean_url, profile)
