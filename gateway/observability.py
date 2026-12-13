"""Observability helpers: Prometheus rendering dan evaluasi golden-set (murni)."""

from __future__ import annotations

from typing import Iterable


def _labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    body = ",".join(f'{k}="{str(v).replace(chr(34), chr(39))}"' for k, v in sorted(labels.items()))
    return "{" + body + "}"


def render_prometheus(samples: Iterable[tuple[str, dict[str, str], float]]) -> str:
    """Render list (name, labels, value) menjadi teks exposition Prometheus."""
    lines: list[str] = []
    typed: set[str] = set()
    for name, labels, value in samples:
        if name not in typed:
            lines.append(f"# TYPE {name} gauge")
            typed.add(name)
        lines.append(f"{name}{_labels(labels)} {value}")
    return "\n".join(lines) + "\n"


def match_expected(text: str, expected: Iterable[str]) -> tuple[bool, list[str]]:
    """Cek semua substring expected muncul (case-insensitive)."""
    haystack = (text or "").lower()
    missing = [e for e in expected if str(e).lower() not in haystack]
    return (not missing, missing)