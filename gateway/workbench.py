"""Advanced Workbench: workflows, benchmark lab, project indexing, background tasks (Phase 12)."""

from __future__ import annotations

import json
import secrets
from typing import Any, Callable, Optional


def topo_sort(steps: list[dict]) -> list[dict]:
    by_id: dict[str, dict] = {}
    for step in steps:
        sid = str(step.get("id") or "").strip()
        if not sid:
            raise ValueError("Setiap step wajib punya id.")
        if sid in by_id:
            raise ValueError(f"id step duplikat: {sid}")
        by_id[sid] = step
    resolved: list[dict] = []
    done: set[str] = set()

    def visit(sid: str, stack: set[str]) -> None:
        if sid in done:
            return
        if sid in stack:
            raise ValueError(f"Siklus dependency terdeteksi pada '{sid}'.")
        stack.add(sid)
        for dep in by_id[sid].get("depends_on") or []:
            if dep not in by_id:
                raise ValueError(f"Dependency '{dep}' tidak ditemukan.")
            visit(dep, stack)
        stack.discard(sid)
        done.add(sid)
        resolved.append(by_id[sid])

    for sid in by_id:
        visit(sid, set())
    return resolved


def validate_workflow(definition: Any) -> list[dict]:
    steps = definition.get("steps") if isinstance(definition, dict) else definition
    if not isinstance(steps, list) or not steps:
        raise ValueError("Workflow harus memiliki minimal satu step.")
    for step in steps:
        if not isinstance(step, dict) or not str(step.get("prompt") or "").strip():
            raise ValueError("Setiap step wajib punya field 'prompt'.")
    return topo_sort(steps)


def score_results(results: list[dict]) -> dict:
    total = len(results)
    passed = sum(1 for r in results if r.get("ok"))
    return {"passed": passed, "total": total, "score": round((passed / total) if total else 0.0, 4)}


def chunk_text(text: str, size: int = 800, overlap: int = 100) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + size)
        chunk = clean[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(clean):
            break
        start = max(0, end - overlap)
    return chunks


class WorkbenchManager:
    def __init__(self, get_pool: Callable[[], Any]):
        self._get_pool = get_pool

    @property
    def pool(self):
        return self._get_pool()

    async def ensure_schema(self) -> None:
        pool = self.pool
        if not pool:
            return
        async with pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, name TEXT NOT NULL,
                    definition JSONB NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS benchmarks (
                    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, name TEXT NOT NULL,
                    cases JSONB NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS benchmark_runs (
                    id BIGSERIAL PRIMARY KEY, benchmark_id TEXT NOT NULL, owner_id TEXT NOT NULL,
                    score NUMERIC(6,4) NOT NULL DEFAULT 0, passed INT NOT NULL DEFAULT 0,
                    total INT NOT NULL DEFAULT 0, results JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS project_index (
                    id BIGSERIAL PRIMARY KEY, owner_id TEXT NOT NULL, path TEXT NOT NULL,
                    chunk_index INT NOT NULL, content TEXT NOT NULL, embedding vector,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (owner_id, path, chunk_index)
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS background_tasks (
                    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, kind TEXT NOT NULL,
                    payload JSONB NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
                    result JSONB, error TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )

    async def create_workflow(self, owner_id: str, name: str, definition: Any) -> dict:
        pool = self.pool
        if not pool:
            raise RuntimeError("Database workbench belum siap.")
        ordered = validate_workflow(definition)
        wid = f"wf_{secrets.token_hex(6)}"
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO workflows (id, owner_id, name, definition) VALUES ($1,$2,$3,$4::jsonb)",
                wid, owner_id, name.strip()[:120], json.dumps({"steps": ordered}),
            )
        return {"id": wid, "name": name.strip()[:120], "steps": ordered}

    async def list_workflows(self, owner_id: str) -> list[dict]:
        pool = self.pool
        if not pool:
            return []
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, name, definition, created_at FROM workflows WHERE owner_id=$1 ORDER BY created_at DESC",
                owner_id,
            )
        out = []
        for r in rows:
            definition = json.loads(r["definition"]) if isinstance(r["definition"], str) else r["definition"]
            out.append({"id": r["id"], "name": r["name"], "steps": definition.get("steps", []),
                        "created_at": r["created_at"].isoformat() if r["created_at"] else None})
        return out

    async def get_workflow(self, owner_id: str, workflow_id: str) -> Optional[dict]:
        pool = self.pool
        if not pool:
            return None
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT id, name, definition FROM workflows WHERE owner_id=$1 AND id=$2", owner_id, workflow_id
            )
        if not row:
            return None
        definition = json.loads(row["definition"]) if isinstance(row["definition"], str) else row["definition"]
        return {"id": row["id"], "name": row["name"], "steps": definition.get("steps", [])}

    async def delete_workflow(self, owner_id: str, workflow_id: str) -> bool:
        pool = self.pool
        if not pool:
            return False
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "DELETE FROM workflows WHERE owner_id=$1 AND id=$2 RETURNING id", owner_id, workflow_id
            )
        return bool(row)

    async def create_benchmark(self, owner_id: str, name: str, cases: list[dict]) -> dict:
        pool = self.pool
        if not pool:
            raise RuntimeError("Database workbench belum siap.")
        if not isinstance(cases, list) or not cases:
            raise ValueError("cases harus array non-kosong.")
        for case in cases:
            if not isinstance(case, dict) or not str(case.get("prompt") or "").strip():
                raise ValueError("Setiap case wajib punya 'prompt'.")
        bid = f"bm_{secrets.token_hex(6)}"
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO benchmarks (id, owner_id, name, cases) VALUES ($1,$2,$3,$4::jsonb)",
                bid, owner_id, name.strip()[:120], json.dumps(cases),
            )
        return {"id": bid, "name": name.strip()[:120], "cases": len(cases)}

    async def list_benchmarks(self, owner_id: str) -> list[dict]:
        pool = self.pool
        if not pool:
            return []
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, name, cases, created_at FROM benchmarks WHERE owner_id=$1 ORDER BY created_at DESC",
                owner_id,
            )
        out = []
        for r in rows:
            cases = json.loads(r["cases"]) if isinstance(r["cases"], str) else r["cases"]
            out.append({"id": r["id"], "name": r["name"], "cases": len(cases),
                        "created_at": r["created_at"].isoformat() if r["created_at"] else None})
        return out

    async def get_benchmark(self, owner_id: str, benchmark_id: str) -> Optional[dict]:
        pool = self.pool
        if not pool:
            return None
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT id, name, cases FROM benchmarks WHERE owner_id=$1 AND id=$2", owner_id, benchmark_id
            )
        if not row:
            return None
        cases = json.loads(row["cases"]) if isinstance(row["cases"], str) else row["cases"]
        return {"id": row["id"], "name": row["name"], "cases": cases}

    async def delete_benchmark(self, owner_id: str, benchmark_id: str) -> bool:
        pool = self.pool
        if not pool:
            return False
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "DELETE FROM benchmarks WHERE owner_id=$1 AND id=$2 RETURNING id", owner_id, benchmark_id
            )
        return bool(row)

    async def save_benchmark_run(self, owner_id: str, benchmark_id: str, results: list[dict]) -> dict:
        pool = self.pool
        summary = score_results(results)
        if not pool:
            return summary
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO benchmark_runs (benchmark_id, owner_id, score, passed, total, results)
                VALUES ($1,$2,$3,$4,$5,$6::jsonb) RETURNING id, created_at
                """,
                benchmark_id, owner_id, summary["score"], summary["passed"], summary["total"], json.dumps(results),
            )
        return {"run_id": row["id"], "created_at": row["created_at"].isoformat() if row["created_at"] else None, **summary}

    async def list_benchmark_runs(self, owner_id: str, benchmark_id: str, limit: int = 20) -> list[dict]:
        pool = self.pool
        if not pool:
            return []
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, benchmark_id, score, passed, total, created_at FROM benchmark_runs WHERE owner_id=$1 AND benchmark_id=$2 ORDER BY id DESC LIMIT $3",
                owner_id, benchmark_id, max(1, min(int(limit), 100)),
            )
        return [
            {"run_id": r["id"], "benchmark_id": r["benchmark_id"], "score": float(r["score"]),
             "passed": int(r["passed"]), "total": int(r["total"]),
             "created_at": r["created_at"].isoformat() if r["created_at"] else None}
            for r in rows
        ]

    async def replace_file_index(self, owner_id: str, path: str, chunks: list[tuple[int, str, str]]) -> int:
        """chunks = [(index, content, vector_string), ...]."""
        pool = self.pool
        if not pool:
            return 0
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM project_index WHERE owner_id=$1 AND path=$2", owner_id, path)
            count = 0
            for idx, content, vec in chunks:
                await conn.execute(
                    """
                    INSERT INTO project_index (owner_id, path, chunk_index, content, embedding)
                    VALUES ($1,$2,$3,$4,$5::vector)
                    """,
                    owner_id, path, idx, content, vec,
                )
                count += 1
        return count

    async def search_index(self, owner_id: str, query_vec: str, top_k: int = 8) -> list[dict]:
        pool = self.pool
        if not pool:
            return []
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT path, chunk_index, content, (embedding <=> $2::vector) AS distance
                FROM project_index
                WHERE owner_id=$1
                ORDER BY embedding <=> $2::vector
                LIMIT $3
                """,
                owner_id, query_vec, max(1, min(int(top_k), 20)),
            )
        return [
            {"path": r["path"], "chunk_index": r["chunk_index"], "content": r["content"],
             "distance": float(r["distance"]) if r["distance"] is not None else 1.0}
            for r in rows
        ]

    async def clear_index(self, owner_id: str) -> str:
        pool = self.pool
        if not pool:
            return "DELETE 0"
        async with pool.acquire() as conn:
            return await conn.execute("DELETE FROM project_index WHERE owner_id=$1", owner_id)

    async def index_stats(self, owner_id: str) -> dict:
        pool = self.pool
        if not pool:
            return {"chunks": 0, "files": 0}
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT COUNT(*) AS chunks, COUNT(DISTINCT path) AS files FROM project_index WHERE owner_id=$1",
                owner_id,
            )
        return {"chunks": int(row["chunks"]), "files": int(row["files"])}

    async def create_task(self, owner_id: str, kind: str, payload: dict) -> dict:
        pool = self.pool
        if not pool:
            raise RuntimeError("Database workbench belum siap.")
        if kind not in ("workflow", "benchmark", "index"):
            raise ValueError("kind harus workflow|benchmark|index.")
        task_id = f"task_{secrets.token_hex(6)}"
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO background_tasks (id, owner_id, kind, payload) VALUES ($1,$2,$3,$4::jsonb)",
                task_id, owner_id, kind, json.dumps(payload or {}),
            )
        return {"task_id": task_id, "kind": kind, "state": "queued"}

    async def list_tasks(self, owner_id: str, limit: int = 50) -> list[dict]:
        pool = self.pool
        if not pool:
            return []
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, kind, state, error, created_at, updated_at FROM background_tasks WHERE owner_id=$1 ORDER BY created_at DESC LIMIT $2",
                owner_id, max(1, min(int(limit), 100)),
            )
        return [
            {"task_id": r["id"], "kind": r["kind"], "state": r["state"], "error": r["error"],
             "created_at": r["created_at"].isoformat() if r["created_at"] else None,
             "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None}
            for r in rows
        ]

    async def get_task(self, owner_id: str, task_id: str) -> Optional[dict]:
        pool = self.pool
        if not pool:
            return None
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT id, owner_id, kind, payload, state, result, error, created_at, updated_at FROM background_tasks WHERE owner_id=$1 AND id=$2",
                owner_id, task_id,
            )
        if not row:
            return None
        result = row["result"]
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except Exception:
                result = None
        return {"task_id": row["id"], "owner_id": row["owner_id"], "kind": row["kind"],
                "payload": row["payload"], "state": row["state"], "result": result,
                "error": row["error"],
                "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None}

    async def cancel_task(self, owner_id: str, task_id: str) -> bool:
        pool = self.pool
        if not pool:
            return False
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "UPDATE background_tasks SET state='cancelled', updated_at=NOW() WHERE owner_id=$1 AND id=$2 AND state IN ('queued','running') RETURNING id",
                owner_id, task_id,
            )
        return bool(row)

    async def claim_next_task(self) -> Optional[dict]:
        pool = self.pool
        if not pool:
            return None
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE background_tasks SET state='running', updated_at=NOW()
                WHERE id = (
                    SELECT id FROM background_tasks WHERE state='queued'
                    ORDER BY created_at ASC LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                RETURNING id, owner_id, kind, payload
                """
            )
        if not row:
            return None
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                payload = {}
        return {"task_id": row["id"], "owner_id": row["owner_id"], "kind": row["kind"], "payload": payload or {}}

    async def complete_task(self, task_id: str, state: str, result: Any = None, error: Optional[str] = None) -> None:
        pool = self.pool
        if not pool:
            return
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE background_tasks SET state=$1, result=$2::jsonb, error=$3, updated_at=NOW() WHERE id=$4",
                state, json.dumps(result) if result is not None else None, error, task_id,
            )