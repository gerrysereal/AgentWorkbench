"""Golden-set evaluation via gateway chat completions.

Contoh:
  python eval.py --base-url http://127.0.0.1:8000 --key "$GATEWAY_API_KEY"
  python eval.py --cases eval_cases.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

from observability import match_expected

DEFAULT_CASES = [
    {
        "name": "greeting-deterministic",
        "prompt": "Balas tepat satu kata: halo",
        "expect": ["halo"],
        "max_tokens": 16,
    },
    {
        "name": "code-snippet",
        "prompt": "Tulis satu baris Python yang mencetak 'ok'.",
        "expect": ["print"],
        "max_tokens": 64,
    },
    {
        "name": "arithmetic",
        "prompt": "Berapa hasil 7 * 6? Jawab singkat dengan angka.",
        "expect": ["42"],
        "max_tokens": 32,
    },
]


def _post(base_url: str, key: str, path: str, payload: dict, timeout: int) -> dict:
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def run_case(base_url: str, key: str, case: dict, timeout: int = 120) -> dict:
    payload = {
        "model": case.get("model", "fast"),
        "messages": [{"role": "user", "content": case["prompt"]}],
        "max_tokens": int(case.get("max_tokens", 256)),
        "stream": False,
    }
    try:
        data = _post(base_url, key, "/v1/chat/completions", payload, timeout)
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
        ok, missing = match_expected(text, case.get("expect", []))
        return {"name": case.get("name"), "ok": ok, "missing": missing, "output": text[:400]}
    except urllib.error.HTTPError as e:
        return {"name": case.get("name"), "ok": False, "error": f"HTTP {e.code}: {e.read().decode()[:200]}"}
    except Exception as e:
        return {"name": case.get("name"), "ok": False, "error": str(e)[:200]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.getenv("GATEWAY_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--key", default=os.getenv("GATEWAY_API_KEY", ""))
    parser.add_argument("--cases", default="")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    if not args.key:
        print("GATEWAY_API_KEY belum diset (atau --key).", file=sys.stderr)
        return 2
    cases = DEFAULT_CASES
    if args.cases:
        with open(args.cases, encoding="utf-8") as f:
            cases = json.load(f)
    results = [run_case(args.base_url, args.key, c, args.timeout) for c in cases]
    passed = sum(1 for r in results if r.get("ok"))
    for r in results:
        status = "PASS" if r.get("ok") else "FAIL"
        detail = r.get("error") or ("missing=" + ",".join(r.get("missing", [])) if r.get("missing") else "")
        print(f"[{status}] {r.get('name')} {detail}")
    print(f"\nScore: {passed}/{len(results)}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())