import asyncio
import os
import re
import subprocess
from pathlib import Path

from exec_policy import ExecutionDenied, MAX_OUTPUT_CHARS, run_command

SAST_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    ("HIGH", "Hardcoded Secret / Token", re.compile(r"""(?i)(api[_-]?key|secret[_-]?key|password|passwd|auth[_-]?token)\s*[:=]\s*["'][A-Za-z0-9_\-./+=]{12,}["']""")),
    ("HIGH", "Command Execution / Shell", re.compile(r"""\b(os\.system|subprocess\.(?:run|Popen|call|check_output)|child_process\.exec|eval\(|exec\()\b""")),
    ("MEDIUM", "Raw SQL String Interpolation", re.compile(r"""(?i)(SELECT|INSERT|UPDATE|DELETE)\b[^\n"']*(\+|%s|\$\{|\{\{)""")),
    ("MEDIUM", "Insecure TLS / Verify Disabled", re.compile(r"""(?i)(verify\s*=\s*False|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['"]?0['"]?|InsecureSkipVerify\s*:\s*true)""")),
]

CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".php", ".rb",
    ".sh", ".bash", ".yaml", ".yml", ".tf", ".json", ".env.example", "dockerfile",
}


def _rel_path(raw_path: str, workspace_root: Path) -> str:
    try:
        return str(Path(raw_path).resolve().relative_to(workspace_root.resolve()))
    except Exception:
        return raw_path


def _run_cmd(cmd: list[str], cwd: Path, timeout_sec: int = 60) -> str:
    try:
        proc = run_command(cmd, cwd, timeout_sec)
        out = (proc.stdout or "").strip()[:MAX_OUTPUT_CHARS]
        err = (proc.stderr or "").strip()[:MAX_OUTPUT_CHARS]
        if not out and not err:
            return "(bersih / tidak ada temuan)"
        if out and err:
            return f"{out}\n{err}"
        return out or err
    except ExecutionDenied as e:
        return f"Eksekusi ditolak (exec-policy): {e}"
    except FileNotFoundError:
        return f"Tool {cmd[0]} tidak tersedia."
    except subprocess.TimeoutExpired:
        return f"Timeout ({timeout_sec}s) saat menjalankan {' '.join(cmd)}."
    except Exception as e:
        return f"Error menjalankan {' '.join(cmd)}: {e}"


async def run_gitleaks(target: Path, workspace_root: Path) -> str:
    cmd = ["gitleaks", "detect", "--source", str(target), "--no-git", "--exit-code", "0", "--redact"]
    return await asyncio.to_thread(_run_cmd, cmd, workspace_root, 40)


async def run_trivy(target: Path, workspace_root: Path, scanners: str = "vuln,misconfig,secret") -> str:
    cmd = ["trivy", "fs", "--quiet", "--scanners", scanners, "--severity", "CRITICAL,HIGH,MEDIUM", str(target)]
    return await asyncio.to_thread(_run_cmd, cmd, workspace_root, 90)


async def run_sast_patterns(target: Path, workspace_root: Path) -> str:
    def _scan_sync() -> list[str]:
        findings: list[str] = []
        root_resolved = target.resolve()
        for f in sorted(root_resolved.rglob("*")):
            if not f.is_file() or f.stat().st_size > 512_000:
                continue
            name_l = f.name.lower()
            if name_l not in CODE_EXTS and f.suffix.lower() not in CODE_EXTS:
                continue
            try:
                lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
            except Exception:
                continue
            rel = _rel_path(str(f), root_resolved)
            for idx, line in enumerate(lines, start=1):
                for sev, title, pat in SAST_RULES:
                    if pat.search(line):
                        findings.append(f"- [{sev}] {title} @ `{rel}:{idx}`: `{line.strip()[:110]}`")
                        if len(findings) >= 25:
                            return findings
        return findings

    hits = await asyncio.to_thread(_scan_sync)
    if not hits:
        return "Tidak ada pola SAST berbahaya terdeteksi."
    return "\n".join(hits)


async def run_full_audit(subpath: str = ".", workspace_root_str: str = "/workspace") -> str:
    ws_root = Path(workspace_root_str)
    target = (ws_root / subpath).resolve()
    if not str(target).startswith(str(ws_root.resolve())) or not target.exists():
        return "Path target tidak valid atau di luar workspace."

    gl, tv, sast = await asyncio.gather(
        run_gitleaks(target, ws_root),
        run_trivy(target, ws_root),
        run_sast_patterns(target, ws_root),
    )
    return (
        f"### Audit Workspace: `{_rel_path(str(target), ws_root)}`\n\n"
        f"#### Gitleaks\n```text\n{gl[:2200]}\n```\n\n"
        f"#### Trivy\n```text\n{tv[:3500]}\n```\n\n"
        f"#### SAST Patterns\n{sast[:2500]}"
    )
