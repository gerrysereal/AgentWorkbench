import asyncio
import hashlib
import ipaddress
import json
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

NUCLEI_TEMPLATES_DIR = os.getenv("NUCLEI_TEMPLATES_DIR", "/opt/nuclei-templates")
USER_AGENT = "EngineeringTeam-QA-Scanner/1.0 (+authorized-security-test)"

SENSITIVE_PATHS = [
    "/.env", "/.git/HEAD", "/.git/config", "/robots.txt", "/sitemap.xml",
    "/.well-known/security.txt", "/swagger.json", "/openapi.json", "/v3/api-docs",
    "/api-docs", "/graphql", "/actuator/health", "/actuator/env", "/phpinfo.php",
    "/server-status", "/api/health", "/admin", "/login",
]

SECURITY_HEADERS = [
    "strict-transport-security", "content-security-policy", "x-frame-options",
    "x-content-type-options", "referrer-policy", "permissions-policy",
]

ERROR_SIGNATURES = [
    "SQLSTATE", "PG::SyntaxError", "psycopg2", "asyncpg", "PDOException",
    "MySQLSyntaxErrorException", "You have an error in your SQL syntax",
    "ORA-009", "SQLite3::SQLException", "Traceback (most recent call last)",
    "ReferenceError:", "TypeError:",
]

JS_SECRET_PATTERNS = [
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Google API Key", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
    ("Stripe Live Key", re.compile(r"sk_live_[0-9a-zA-Z]{20,}")),
    ("JWT Token", re.compile(r"eyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}")),
    ("Private Key Header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]

API_ROUTE_RE = re.compile(r"""["'`](/api/[A-Za-z0-9_./{}:-]{1,80}|/v[1-3]/[A-Za-z0-9_./{}:-]{1,80})["'`]""")
FORM_RE = re.compile(r"<form\b([^>]*)>(.*?)</form>", re.IGNORECASE | re.DOTALL)
INPUT_RE = re.compile(r"<input\b([^>]*)>", re.IGNORECASE)
SCRIPT_SRC_RE = re.compile(r"""<script\b[^>]*\bsrc=["']([^"']+)["']""", re.IGNORECASE)


def _is_ip_public(ip_str: str) -> bool:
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
    if "." not in host and not _is_ip_public(host):
        raise ValueError("Hostname internal/single-label diblokir oleh kebijakan anti-SSRF.")

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise ValueError(f"DNS lookup gagal untuk '{host}': {e}")

    resolved_ips = {info[4][0] for info in infos if info[4]}
    if not resolved_ips:
        raise ValueError(f"Tidak ada IP yang ter-resolve untuk '{host}'.")
    for ip_str in resolved_ips:
        if not _is_ip_public(ip_str):
            raise ValueError(f"Target resolve ke alamat non-publik ({ip_str}); diblokir anti-SSRF.")
    return url, host, port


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
    for _ in range(max_redirects + 1):
        validate_public_url(cur_url)
        resp = await client.request(method, cur_url, headers=headers, follow_redirects=False)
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
                return f"TLS={proto}, Cipher={cipher}, Issuer={issuer}, Expiry={exp_info}"
    except Exception as e:
        return f"TLS check gagal: {e}"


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
    for attrs, body in FORM_RE.findall(html)[:6]:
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


async def audit_web_target_async(target_url: str) -> str:
    try:
        clean_url, host, port = validate_public_url(target_url)
    except ValueError as e:
        return f"Target ditolak: {e}"

    timeout = httpx.Timeout(8.0, connect=5.0)
    base_headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/json,*/*;q=0.8"}

    async with httpx.AsyncClient(timeout=timeout, verify=True, headers=base_headers) as client:
        try:
            resp, chain = await _safe_request(client, "GET", clean_url)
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
        present_headers = {h: h_lower[h][:120] for h in SECURITY_HEADERS if h in h_lower}
        server_fp = {k: h_lower[k] for k in ("server", "x-powered-by", "via", "x-aspnet-version", "cf-ray") if k in h_lower}
        cookie_issues = _audit_cookies(resp)

        cors_findings: list[str] = []
        for test_origin in ("https://evil.example.invalid", "null"):
            try:
                c_resp = await client.get(final_url, headers={"Origin": test_origin}, follow_redirects=False)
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
                    p_resp = await client.get(origin + path, follow_redirects=False)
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
                    if p_resp.status_code == 200 and path in ("/.env", "/.git/HEAD", "/.git/config", "/robots.txt", "/actuator/env"):
                        snippet = " | snippet: " + re.sub(r"\s+", " ", p_resp.text[:140]).strip()
                    path_hits.append(f"`{path}` -> HTTP {p_resp.status_code} ({ctype or 'n/a'}, {len(p_resp.content)}B){snippet}")
                except Exception:
                    return

        await asyncio.gather(*[_probe_path(p) for p in SENSITIVE_PATHS])

        html_text = resp.text[:150000] if "html" in h_lower.get("content-type", "").lower() else ""
        forms = _extract_forms(html_text) if html_text else []
        api_routes = set(API_ROUTE_RE.findall(html_text))
        js_secrets: list[str] = []

        for label, pat in JS_SECRET_PATTERNS:
            if pat.search(html_text):
                js_secrets.append(f"{label} di HTML utama")

        checked_js = 0
        for src_val in SCRIPT_SRC_RE.findall(html_text)[:6]:
            if checked_js >= 2:
                break
            js_url = urllib.parse.urljoin(final_url, src_val)
            if urllib.parse.urlparse(js_url).netloc != final_parsed.netloc:
                continue
            try:
                validate_public_url(js_url)
                j_resp = await client.get(js_url, follow_redirects=False)
                if j_resp.status_code == 200 and len(j_resp.content) <= 300_000:
                    checked_js += 1
                    j_txt = j_resp.text
                    api_routes.update(API_ROUTE_RE.findall(j_txt))
                    for label, pat in JS_SECRET_PATTERNS:
                        if pat.search(j_txt):
                            js_secrets.append(f"{label} di `{src_val}`")
            except Exception:
                continue

    lines = [
        f"### Web Security Audit: `{final_url}`",
        f"- **Redirect/Status:** {' -> '.join(chain)}",
        f"- **TLS:** {tls_line}",
        f"- **Fingerprint:** {json.dumps(server_fp) if server_fp else 'minimal'}",
        f"- **Missing Security Headers ({len(missing_headers)}):** {', '.join(missing_headers) or 'tidak ada'}",
        f"- **Present Security Headers:** {json.dumps(present_headers) if present_headers else 'tidak ada'}",
        f"- **Cookie Issues:** {'; '.join(cookie_issues) if cookie_issues else 'tidak ada'}",
        f"- **CORS Misconfig Probe:** {'; '.join(cors_findings) if cors_findings else 'aman'}",
        "",
        "#### Sensitive Path & Endpoint Discovery",
        *(["- " + h for h in path_hits[:20]] if path_hits else ["- Tidak ada path sensitif terbuka yang lolos filter soft-404."]),
        "",
        "#### Attack Surface",
        f"- **Forms:** {'; '.join(forms) if forms else 'tidak ada form HTML'}",
        f"- **API Routes:** {', '.join(sorted(api_routes)[:20]) if api_routes else 'tidak ditemukan'}",
        f"- **Client-Side Secrets:** {'; '.join(js_secrets) if js_secrets else 'tidak terdeteksi'}",
    ]
    return "\n".join(lines)[:4200]


async def probe_web_endpoint_async(target_url: str, method: str = "GET", checks: str = "methods,cors,reflection,headers") -> str:
    try:
        clean_url, _, _ = validate_public_url(target_url)
    except ValueError as e:
        return f"Target ditolak: {e}"

    clean_method = method.strip().upper()
    if clean_method not in ("GET", "HEAD", "OPTIONS"):
        clean_method = "GET"
    wanted = {c.strip().lower() for c in checks.split(",") if c.strip()}
    results: list[str] = [f"### Active Endpoint Probe: `{clean_url}`"]

    async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=5.0), headers={"User-Agent": USER_AGENT}) as client:
        if "methods" in wanted:
            try:
                opt = await client.request("OPTIONS", clean_url, follow_redirects=False)
                allow = opt.headers.get("allow") or opt.headers.get("access-control-allow-methods") or "n/a"
                trc = await client.request("TRACE", clean_url, follow_redirects=False)
                results.append(f"- **HTTP Methods:** OPTIONS={opt.status_code} (Allow: `{allow}`), TRACE={trc.status_code}")
            except Exception as e:
                results.append(f"- **HTTP Methods:** error ({e})")

        if "cors" in wanted:
            cors_hits = []
            for org in ("https://evil.example.invalid", "null"):
                try:
                    r = await client.request(clean_method, clean_url, headers={"Origin": org}, follow_redirects=False)
                    acao = r.headers.get("access-control-allow-origin")
                    acac = r.headers.get("access-control-allow-credentials")
                    if acao:
                        cors_hits.append(f"Origin={org} => ACAO=`{acao}` ACAC=`{acac}`")
                except Exception:
                    pass
            results.append(f"- **CORS Probe:** {'; '.join(cors_hits) if cors_hits else 'tidak ada header ACAO pada Origin asing'}")

        if "headers" in wanted:
            try:
                r = await client.get(clean_url, headers={"X-Forwarded-Host": "evil-host.example.invalid"}, follow_redirects=False)
                reflected_host = "evil-host.example.invalid" in (r.text[:30000] + str(r.headers.get("location", "")))
                cache_ctrl = r.headers.get("cache-control", "none")
                results.append(
                    f"- **Header/Cache Probe:** X-Forwarded-Host reflected={'YA' if reflected_host else 'tidak'}, Cache-Control=`{cache_ctrl}`"
                )
            except Exception as e:
                results.append(f"- **Header/Cache Probe:** error ({e})")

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
                r = await client.get(probe_url, follow_redirects=False)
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
                results.append(f"- **Input Reflection & Error Probe:** error ({e})")

    return "\n".join(results)[:2800]


def _run_nuclei_sync(target_url: str, profile: str) -> str:
    profiles = {
        "quick": {"tags": "misconfig,exposure,cors,headers,ssl,tech", "severity": "low,medium,high,critical"},
        "api": {"tags": "api,swagger,graphql,exposure,misconfig,token", "severity": "low,medium,high,critical"},
        "cve": {"tags": "cve,misconfig,exposure,default-login", "severity": "medium,high,critical"},
    }
    cfg = profiles.get(profile.strip().lower(), profiles["quick"])
    cmd = [
        "nuclei", "-u", target_url, "-tags", cfg["tags"], "-severity", cfg["severity"],
        "-c", "5", "-bs", "5", "-rl", "15", "-timeout", "5", "-retries", "1", "-mhe", "15",
        "-ni", "-silent", "-nc", "-jsonl",
    ]
    if os.path.isdir(NUCLEI_TEMPLATES_DIR):
        cmd.extend(["-t", NUCLEI_TEMPLATES_DIR])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=65)
    except FileNotFoundError:
        return "Binary `nuclei` tidak terpasang."
    except subprocess.TimeoutExpired:
        return f"Nuclei (profile={profile}) timeout 65s untuk `{target_url}`."
    except Exception as e:
        return f"Gagal menjalankan Nuclei: {e}"

    findings: list[tuple[int, str]] = []
    seen: set[tuple[str, str]] = set()
    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}

    for line in (proc.stdout or "").splitlines():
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
    if not findings:
        return f"### Nuclei Scan (`{profile}`): `{target_url}`\nTidak ada temuan pada `{cfg['severity']}`."
    return f"### Nuclei Scan (`{profile}`): `{target_url}` ({len(findings)} temuan)\n" + "\n".join(row for _, row in findings[:25])


async def run_nuclei_scan_async(target_url: str, profile: str = "quick") -> str:
    try:
        clean_url, _, _ = validate_public_url(target_url)
    except ValueError as e:
        return f"Target ditolak: {e}"
    return await asyncio.to_thread(_run_nuclei_sync, clean_url, profile)
