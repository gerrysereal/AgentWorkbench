"""Token optimization: heuristic router, kompresi konteks, pruning riwayat,
eligibility semantic cache, dan estimasi biaya model.

Semua fungsi di modul ini murni (tanpa I/O) agar mudah diuji dan dipakai ulang.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Optional

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
MULTISPACE_RE = re.compile(r"[ \t]{2,}")
CODE_SIGNAL_RE = re.compile(
    r"```|\b(def|function|class|import|SELECT\s+.+\s+FROM|CREATE\s+TABLE|PATCH|refactor|debug)\b",
    re.IGNORECASE,
)
SECURITY_SIGNAL_RE = re.compile(
    r"\b(vulnerab|security|audit|ssrf|xss|injection|nuclei|exploit|keamanan)\b",
    re.IGNORECASE,
)
DEEP_SIGNAL_RE = re.compile(
    r"\b(jelaskan|analisis|arsitektur|desain|bandingkan|review|research|investigasi)\b",
    re.IGNORECASE,
)


def compress_context(text: str, max_chars: int = 8000) -> str:
    """Kompresi deterministik: buang ANSI, rapikan spasi, hapus baris kosong beruntun,
    dan pangkas head+tail bila melewati batas."""
    if not text:
        return ""
    out = ANSI_RE.sub("", text)
    lines: list[str] = []
    prev_blank = False
    prev_line: Optional[str] = None
    for raw in out.splitlines():
        line = MULTISPACE_RE.sub(" ", raw.rstrip())
        stripped = line.strip()
        if not stripped:
            if not prev_blank:
                lines.append("")
            prev_blank = True
            prev_line = None
            continue
        if stripped == prev_line:
            continue  # dedupe baris identik berurutan
        prev_blank = False
        prev_line = stripped
        if len(stripped) > 400:
            stripped = stripped[:397] + "..."
        lines.append(stripped)
    joined = "\n".join(lines).strip()
    if len(joined) <= max_chars:
        return joined
    head = (max_chars * 2) // 3
    tail = max_chars // 3
    return joined[:head] + "\n[...konteks dipangkas...]\n" + joined[-tail:]


def prune_history(turns: list[tuple[str, str]], max_total_chars: int) -> list[tuple[str, str]]:
    """Pangkas riwayat (role, content) dari terbaru hingga total karakter terpenuhi."""
    if max_total_chars <= 0:
        return []
    kept: list[tuple[str, str]] = []
    total = 0
    for role, content in reversed(turns or []):
        c = compress_context(content, max_chars=2000)
        if total + len(c) > max_total_chars:
            break
        kept.append((role, c))
        total += len(c)
    kept.reverse()
    return kept


@dataclass(frozen=True)
class RouteDecision:
    tier: str  # offensive | code | worker | fast
    reason: str


def intelligent_route(domain: str, mode: str, task: str, context_len: int = 0) -> RouteDecision:
    """Pilih tier model berdasarkan domain, mode, dan sinyal kompleksitas tugas."""
    text = task or ""
    if mode == "offensive":
        return RouteDecision("offensive", "mode offensive menuntut model kalibrasi keamanan")
    if domain == "devsecops":
        return RouteDecision("code", "domain devsecops: analisis keamanan butuh model kuat")
    if domain == "office":
        return RouteDecision("fast", "domain office: jawaban ringkas berbasis RAG")

    score = 0
    if len(text) > 600:
        score += 2
    elif len(text) > 250:
        score += 1
    if context_len > 4000:
        score += 2
    elif context_len > 1500:
        score += 1
    if CODE_SIGNAL_RE.search(text):
        score += 2
    if SECURITY_SIGNAL_RE.search(text):
        score += 1
    if DEEP_SIGNAL_RE.search(text):
        score += 1

    if domain == "code" or CODE_SIGNAL_RE.search(text):
        return RouteDecision("code", "sinyal kode terdeteksi")
    if mode == "fast":
        return RouteDecision("fast", "mode fast eksplisit")
    if score >= 4:
        return RouteDecision("worker", f"kompleksitas tinggi (score={score})")
    return RouteDecision("fast", f"tugas ringan (score={score})")


def cache_eligible(domain: str, mode: str, use_tools: bool, has_auth: bool) -> bool:
    """Cache hanya untuk jalur advisory tanpa tool dan tanpa kredensial."""
    if mode == "offensive":
        return False
    if use_tools or has_auth:
        return False
    return True


# Harga default kosong: biaya hanya dihitung bila operator mengisi MODEL_PRICING_JSON.
DEFAULT_PRICING: dict[str, tuple[float, float]] = {}


def load_pricing(raw: str = "") -> dict[str, tuple[float, float]]:
    """Muat harga per 1M token (input, output) dari JSON env MODEL_PRICING_JSON."""
    raw = (raw or "").strip() or os.getenv("MODEL_PRICING_JSON", "").strip()
    if not raw:
        return dict(DEFAULT_PRICING)
    try:
        parsed = json.loads(raw)
    except Exception:
        return dict(DEFAULT_PRICING)
    out: dict[str, tuple[float, float]] = {}
    if isinstance(parsed, dict):
        for model, val in parsed.items():
            try:
                if isinstance(val, dict):
                    out[model] = (float(val.get("input", 0)), float(val.get("output", 0)))
                elif isinstance(val, (list, tuple)) and len(val) >= 2:
                    out[model] = (float(val[0]), float(val[1]))
            except Exception:
                continue
    return out


def estimate_cost(
    model: str,
    in_tok: int,
    out_tok: int,
    pricing: dict[str, tuple[float, float]],
) -> float:
    """Estimasi biaya USD dari token; 0 bila model tidak ada di tabel harga."""
    key = (model or "").lower()
    rate = pricing.get(model or "") or pricing.get(key)
    if rate is None:
        for name, value in pricing.items():
            if name and name.lower() in key:
                rate = value
                break
    if rate is None:
        return 0.0
    return (max(0, in_tok) * rate[0] + max(0, out_tok) * rate[1]) / 1_000_000.0


def fallback_info(resolved_model: str, chain: list[str]) -> tuple[int, bool]:
    """Perkiraan jumlah attempt & apakah fallback terjadi dari nama model yang menjawab."""
    def base(spec: str) -> str:
        return (spec or "").split(":", 1)[-1].strip().lower()

    target = (resolved_model or "").strip().lower()
    for idx, spec in enumerate(chain or []):
        if base(spec) == target:
            return idx + 1, idx > 0
    return 1, False