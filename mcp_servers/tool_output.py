"""Kompresi output tool sebelum masuk ke konteks LLM.

Tujuan: hemat token tanpa membuang bukti penting. Konservatif: buang ANSI/kontrol,
rapikan spasi, hapus duplikat berurutan & baris kosong berlebih, lalu pangkas
head+tail dengan penanda eksplisit.
"""

from __future__ import annotations

import re

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTISPACE_RE = re.compile(r"[ \t]{2,}")


def compress_tool_output(text: str, max_chars: int = 6000) -> str:
    if not text:
        return ""
    out = _ANSI_RE.sub("", text)
    out = _CTRL_RE.sub("", out)
    lines: list[str] = []
    prev_blank = False
    prev_line: str | None = None
    for raw in out.splitlines():
        line = _MULTISPACE_RE.sub(" ", raw.rstrip())
        stripped = line.strip()
        if not stripped:
            if not prev_blank:
                lines.append("")
            prev_blank = True
            prev_line = None
            continue
        if stripped == prev_line:
            continue
        prev_blank = False
        prev_line = stripped
        lines.append(stripped)
    joined = "\n".join(lines).strip()
    if len(joined) <= max_chars:
        return joined
    head = (max_chars * 3) // 4
    tail = max_chars // 4
    return joined[:head] + "\n[...output tool dipangkas...]\n" + joined[-tail:]