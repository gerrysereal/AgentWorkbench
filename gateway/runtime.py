"""Agent Runtime Evolution: dekomposisi tugas, quality gate, memory keys,
dan permission tool (pure logic, tanpa I/O)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

# ---- Task decomposition ----

NUMBERED_RE = re.compile(r"(?m)^\s*(?:\d+[\.\)]|[-*•])\s+(.+)$")
STEP_RE = re.compile(r"(?i)\b(lalu|kemudian|setelah itu|selanjutnya|berikutnya|also|then|next)\b")


@dataclass(frozen=True)
class Step:
    index: int
    title: str
    prompt: str


def should_decompose(mode: str, task: str) -> bool:
    """Apakah tugas perlu didekomposisi menjadi beberapa langkah."""
    if mode == "deep":
        return True
    if mode == "offensive":
        return False  # full-chain offensive sudah punya panduan sendiri
    text = task or ""
    if len(text) > 900:
        return True
    if len(NUMBERED_RE.findall(text)) >= 2:
        return True
    if len(STEP_RE.findall(text)) >= 2:
        return True
    return False


def decompose_heuristic(task: str, max_steps: int = 5) -> list[Step]:
    """Fallback dekomposisi offline bila planner LLM gagal."""
    text = (task or "").strip()
    if not text:
        return [Step(0, "task", text)]
    matches = NUMBERED_RE.findall(text)
    if len(matches) >= 2:
        items = [m.strip() for m in matches][:max_steps]
    else:
        # Pecah per kalimat/klausa utama.
        parts = [p.strip(" \t;") for p in re.split(r"[;\n]", text)]
        parts = [p for p in parts if p]
        if len(parts) >= 2:
            items = parts[:max_steps]
        else:
            items = [text]
    return [Step(i, s[:80], s) for i, s in enumerate(items)]


# ---- Quality gate / evaluation ----

SORRY_RE = re.compile(r"\b(maaf|sorry|tidak dapat|tidak bisa|cannot|unable|gagal)\b", re.IGNORECASE)
HEDGE_RE = re.compile(r"\b(mungkin|sepertinya|I think|perhaps|maybe)\b", re.IGNORECASE)


def assess_output_quality(text: str) -> tuple[int, list[str]]:
    """Skor kualitas output 0-100 (heuristik) + daftar masalah."""
    issues: list[str] = []
    t = (text or "").strip()
    if not t:
        return 0, ["kosong"]
    score = 60
    if len(t) < 20:
        score -= 30
        issues.append("terlalu pendek")
    if SORRY_RE.search(t):
        score -= 30
        issues.append("indikasi refusal/ketidakmampuan")
    if HEDGE_RE.search(t):
        score -= 10
        issues.append("terlalu banyak hedging")
    if not re.search(r"[.!?)\"'\u00bb\u201d]$", t):
        score -= 10
        issues.append("jawaban tampak terpotong")
    if len(t) > 12000:
        score -= 10
        issues.append("terlalu panjang")
    return max(0, min(100, score)), issues


def plan_to_text(steps: list[Step]) -> str:
    return "\n".join(f"{s.index + 1}. {s.title}" for s in steps)


# ---- Persistent memory ----

def memory_key(owner_id: str, domain: str, key: str) -> str:
    return f"{owner_id}|{domain}|{key.strip().lower()}"


def build_memory_block(notes: list[tuple[str, str]], max_chars: int = 2000) -> str:
    """Susun blok <memory> dari catatan (key, content)."""
    if not notes:
        return ""
    lines = ["<memory>"]
    total = 0
    for key, content in notes:
        entry = f"- [{key}]: {content.strip()}"
        if total + len(entry) > max_chars:
            break
        lines.append(entry)
        total += len(entry)
    lines.append("</memory>")
    return "\n".join(lines)


# ---- Tool permission (sisi gateway untuk referensi; enforced di mcp-hub) ----

def tool_id(tool_name: str) -> str:
    return (tool_name or "").strip()


def allowed_tools(role: str, permissions: dict[str, frozenset]) -> frozenset:
    if role == "admin":
        return frozenset(permissions.get("_all", frozenset()))
    return permissions.get(role, frozenset())


def tool_allowed(role: str, tool_name: str, permissions: dict[str, frozenset]) -> bool:
    if role == "admin":
        return True
    return tool_id(tool_name) in permissions.get(role, frozenset())