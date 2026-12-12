"""Quality evaluation / benchmark router heuristik (offline, tanpa panggilan LLM).

Jalankan:  python benchmark.py            # evaluasi dataset internal
           python benchmark.py --live     # optional: kirim 1 task ringan ke gateway
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

from optimization import intelligent_route

CASES = [
    {"domain": "code", "mode": "offensive", "task": "audit keamanan", "expected": "offensive"},
    {"domain": "devsecops", "mode": "auto", "task": "audit repo", "expected": "code"},
    {"domain": "office", "mode": "auto", "task": "ringkas dokumen", "expected": "fast"},
    {"domain": "code", "mode": "auto", "task": "refactor function login ```def login():```", "expected": "code"},
    {"domain": "infra", "mode": "auto", "task": "halo", "expected": "fast"},
    {"domain": "infra", "mode": "fast", "task": "tugas apa pun", "expected": "fast"},
    {
        "domain": "infra",
        "mode": "deep",
        "task": "Jelaskan dan analisis arsitektur multi-region ini secara menyeluruh " * 4,
        "context_len": 6000,
        "expected": "worker",
    },
]


def evaluate() -> int:
    ok = 0
    for case in CASES:
        decision = intelligent_route(
            case["domain"], case["mode"], case["task"], case.get("context_len", 0)
        )
        matched = decision.tier == case["expected"]
        ok += 1 if matched else 0
        print(f"[{'OK ' if matched else 'MISS'}] {case['domain']}/{case['mode']}: "
              f"expected={case['expected']} got={decision.tier} ({decision.reason})")
    print(f"\nAccuracy: {ok}/{len(CASES)}")
    return 0 if ok == len(CASES) else 1


def live_check(base_url: str, api_key: str) -> int:
    payload = json.dumps({
        "domain": "code", "mode": "fast", "task": "Balas tepat satu kata: ok",
        "session_id": "benchmark-live",
    }).encode()
    req = urllib.request.Request(
        f"{base_url}/v1/agent/run", data=payload,
        headers={"Content-Type": "application/json", "X-API-Key": api_key},
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode())
    print(json.dumps({
        "routing": data.get("routing"),
        "cache": data.get("cache"),
        "cost_usd": data.get("cost_usd"),
        "fallback": data.get("fallback"),
        "tool_calls": data.get("tool_calls"),
    }, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--base-url", default=os.getenv("GATEWAY_URL", "http://127.0.0.1:8000"))
    args = parser.parse_args()
    if args.live:
        return live_check(args.base_url, os.getenv("GATEWAY_API_KEY", ""))
    return evaluate()


if __name__ == "__main__":
    sys.exit(main())