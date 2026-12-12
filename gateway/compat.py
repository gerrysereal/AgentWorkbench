"""VS Code / OpenAI API compatibility helpers (murni, tanpa I/O)."""

from __future__ import annotations

import time
from typing import Any, Optional


def extract_api_key(authorization: Optional[str], x_api_key: Optional[str]) -> Optional[str]:
    """Ambil API key dari header Authorization (Bearer) atau X-API-Key."""
    if x_api_key:
        return x_api_key.strip()
    a = (authorization or "").strip()
    if not a:
        return None
    if a.lower().startswith("bearer "):
        return a[7:].strip()
    return a


def model_catalog_payload(entries: list[tuple[str, str]]) -> dict[str, Any]:
    """OpenAI-style GET /v1/models payload. entries = [(id, owned_by), ...]."""
    now = int(time.time())
    return {
        "object": "list",
        "data": [
            {"id": mid, "object": "model", "created": now, "owned_by": owner}
            for mid, owner in entries
        ],
    }


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict) and str(p.get("type", "")).lower() in ("text", "input_text", "output_text"):
                parts.append(str(p.get("text", "")))
        return " ".join(x for x in parts if x).strip()
    return str(content)


def build_task(messages: list[dict]) -> tuple[str, str, list[tuple[str, str]]]:
    """Konversi roles/messages OpenAI → (system_prompt, task, history_turns)."""
    system_parts: list[str] = []
    non_system: list[dict] = []
    for m in messages or []:
        role = (m.get("role") or "user").lower()
        if role == "system":
            system_parts.append(_content_to_text(m.get("content")))
        else:
            non_system.append(m)

    last_user: Optional[int] = None
    for i, m in enumerate(non_system):
        if (m.get("role") or "user").lower() == "user":
            last_user = i

    if last_user is None:
        task = _content_to_text(messages[-1].get("content")) if messages else ""
        history: list[tuple[str, str]] = []
    else:
        task = _content_to_text(non_system[last_user].get("content"))
        history = [
            ((m.get("role") or "user").lower(), _content_to_text(m.get("content")))
            for m in non_system[:last_user]
        ]
    return "\n".join(system_parts).strip(), task, history


def responses_input_to_text(inp: Any) -> str:
    """OpenAI Responses API `input` (string / list of message items) → text task."""
    if isinstance(inp, str):
        return inp.strip()
    if isinstance(inp, list):
        texts: list[str] = []
        for item in inp:
            if isinstance(item, str):
                texts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "message":
                    texts.append(_content_to_text(item.get("content")))
                elif item.get("type") == "function_call_output":
                    texts.append(_content_to_text(item.get("output")))
        return "\n".join(x for x in texts if x).strip()
    return str(inp or "")


def chat_completion_payload(
    cid: str, model: str, content: str,
    prompt_tokens: int, completion_tokens: int, total_tokens: int,
    finish_reason: str = "stop",
) -> dict[str, Any]:
    return {
        "id": cid, "object": "chat.completion", "created": int(time.time()), "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": total_tokens},
    }


def chat_stream_chunk(cid: str, model: str, delta_text: str, finish_reason: Optional[str] = None) -> dict[str, Any]:
    choice: dict[str, Any] = {"index": 0, "delta": {}, "finish_reason": finish_reason}
    if delta_text:
        choice["delta"] = {"content": delta_text}
    return {"id": cid, "object": "chat.completion.chunk", "created": int(time.time()), "model": model, "choices": [choice]}


def responses_payload(cid: str, model: str, content: str, usage: dict[str, int], status: str = "completed") -> dict[str, Any]:
    return {
        "id": cid, "object": "response", "created": int(time.time()), "model": model, "status": status,
        "output": [{"type": "message", "id": f"msg_{cid}", "role": "assistant",
                     "content": [{"type": "output_text", "text": content}]}],
        "usage": usage,
    }


def responses_delta_event(cid: str, delta_text: str) -> dict[str, Any]:
    return {"type": "response.output_text.delta", "item_id": f"msg_{cid}", "output_index": 0, "content_index": 0, "delta": delta_text}


def responses_completed_event(cid: str, model: str, content: str) -> dict[str, Any]:
    return {"type": "response.completed", "response": {
        "id": cid, "object": "response", "status": "completed", "model": model,
        "output": [{"type": "message", "id": f"msg_{cid}", "role": "assistant",
                     "content": [{"type": "output_text", "text": content}]}],
    }}


def usage_payload(*, input_tokens: int, output_tokens: int, total_tokens: int, requests: int, cache_hits: int, cost_usd: float) -> dict[str, Any]:
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": total_tokens,
            "requests": requests, "cache_hits": cache_hits, "cost_usd": round(cost_usd, 8)}