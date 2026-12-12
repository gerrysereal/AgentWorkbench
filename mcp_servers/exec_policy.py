"""Local execution permission model untuk mcp-hub.

Semua eksekusi subprocess (Gitleaks, Trivy, Nuclei) wajib melewati modul ini:
- Allowlist binary (fail-closed).
- Tanpa shell (tidak ada interpretasi metacharacter).
- Environment disanitasi agar tidak mewariskan secret host.
- Batas output diberlakukan di pemanggil.
"""

import os
import subprocess
from typing import Optional

ALLOWED_BINARIES = frozenset({"gitleaks", "trivy", "nuclei"})
MAX_OUTPUT_CHARS = 200_000
_SAFE_ENV_KEYS = frozenset({"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TMP", "HOME"})


class ExecutionDenied(RuntimeError):
    """Eksekusi ditolak karena melanggar kebijakan izin eksekusi lokal."""


def sanitized_env() -> dict[str, str]:
    """Buang seluruh environment host kecuali kunci yang aman & dibutuhkan."""
    return {k: v for k, v in os.environ.items() if k in _SAFE_ENV_KEYS}


def assert_allowed(cmd: list[str]) -> None:
    if not cmd or not isinstance(cmd[0], str) or not cmd[0].strip():
        raise ExecutionDenied("Perintah kosong/tidak valid; eksekusi ditolak.")
    binary = os.path.basename(cmd[0])
    if binary not in ALLOWED_BINARIES:
        raise ExecutionDenied(f"Binary '{binary}' tidak diizinkan oleh kebijakan eksekusi lokal.")
    for arg in cmd[1:]:
        if not isinstance(arg, str):
            raise ExecutionDenied("Argumen non-string tidak diizinkan.")


def run_command(cmd: list[str], cwd, timeout_sec: int) -> subprocess.CompletedProcess:
    assert_allowed(cmd)
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        env=sanitized_env(),
    )


def popen_command(cmd: list[str]) -> subprocess.Popen:
    assert_allowed(cmd)
    return subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=sanitized_env(),
    )