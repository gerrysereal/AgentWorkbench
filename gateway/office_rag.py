import io
import time
from typing import Optional

import asyncpg
import httpx
from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from pypdf import PdfReader

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB
CHUNK_SIZE = 850
CHUNK_OVERLAP = 120


def _chunk_text(text: str) -> list[str]:
    clean = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").splitlines()).strip()
    if not clean:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + CHUNK_SIZE)
        chunks.append(clean[start:end].strip())
        if end >= len(clean):
            break
        start = max(0, end - CHUNK_OVERLAP)
    return [c for c in chunks if c]


async def _embed_texts(mcp_base_url: str, mcp_token: str, texts: list[str]) -> list[list[float]]:
    headers = {"Authorization": f"Bearer {mcp_token}"} if mcp_token else {}
    async with httpx.AsyncClient(timeout=45.0) as client:
        resp = await client.post(f"{mcp_base_url.rstrip('/')}/internal/embed", json={"texts": texts}, headers=headers)
        resp.raise_for_status()
        return resp.json().get("vectors") or []


async def embed_texts(mcp_base_url: str, mcp_token: str, texts: list[str]) -> list[list[float]]:
    """Alias publik untuk embedding via mcp-hub (dipakai semantic cache gateway)."""
    return await _embed_texts(mcp_base_url, mcp_token, texts)


async def prefetch_office_context(
    db_pool: Optional[asyncpg.Pool],
    mcp_base_url: str,
    mcp_token: str,
    query: str,
    owner_id: str = "global",
    top_k: int = 3,
) -> tuple[str, int, int, int]:
    """Kembalikan (konteks, jumlah chunk, embed_ms, retrieve_ms) untuk observability RAG."""
    if not db_pool or not query.strip():
        return "", 0, 0, 0
    try:
        t_embed = time.perf_counter()
        vecs = await _embed_texts(mcp_base_url, mcp_token, [query])
        embed_ms = int((time.perf_counter() - t_embed) * 1000)
        if not vecs:
            return "", 0, embed_ms, 0
        q_vec = "[" + ",".join(f"{v:.6f}" for v in vecs[0]) + "]"
        t_retr = time.perf_counter()
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT d.source, d.title, d.owner_id, c.content
                FROM knowledge_chunks c
                JOIN knowledge_documents d ON d.id = c.document_id
                WHERE d.owner_id IN ('global', $1)
                ORDER BY c.embedding <=> $2::vector
                LIMIT $3
                """,
                owner_id,
                q_vec,
                max(1, min(top_k, 6)),
            )
        retrieve_ms = int((time.perf_counter() - t_retr) * 1000)
        if not rows:
            return "", 0, embed_ms, retrieve_ms
        blocks = [
            f"[Dokumen: {r['title']} | Sumber: {r['source']} | Scope: {r['owner_id']}]\n{r['content']}"
            for r in rows
        ]
        return "\n\n---\n\n".join(blocks), len(rows), embed_ms, retrieve_ms
    except Exception:
        return "", 0, 0, 0


def build_rag_router(tenant_manager, get_pool_fn, mcp_base_url: str, mcp_token: str) -> APIRouter:
    router = APIRouter()

    @router.get("/v1/knowledge/documents")
    async def list_documents(x_api_key: Optional[str] = Header(default=None)):
        actor = await tenant_manager.authenticate(x_api_key)
        pool = get_pool_fn()
        if not pool:
            return {"documents": []}
        async with pool.acquire() as conn:
            if actor.role == "admin":
                rows = await conn.fetch(
                    """
                    SELECT d.id, d.owner_id, d.source, d.title, d.category, d.created_at,
                           COUNT(c.id) AS chunk_count
                    FROM knowledge_documents d
                    LEFT JOIN knowledge_chunks c ON c.document_id = d.id
                    GROUP BY d.id
                    ORDER BY d.created_at DESC
                    LIMIT 100
                    """
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT d.id, d.owner_id, d.source, d.title, d.category, d.created_at,
                           COUNT(c.id) AS chunk_count
                    FROM knowledge_documents d
                    LEFT JOIN knowledge_chunks c ON c.document_id = d.id
                    WHERE d.owner_id IN ('global', $1)
                    GROUP BY d.id
                    ORDER BY d.created_at DESC
                    LIMIT 100
                    """,
                    actor.user_id,
                )
        return {
            "documents": [
                {
                    "id": r["id"],
                    "owner_id": r["owner_id"],
                    "source": r["source"],
                    "title": r["title"],
                    "category": r["category"],
                    "chunk_count": int(r["chunk_count"]),
                    "can_delete": actor.role == "admin" or r["owner_id"] == actor.user_id,
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                }
                for r in rows
            ]
        }

    @router.post("/v1/knowledge/upload")
    async def upload_document(
        file: UploadFile = File(...),
        title: str = Form(default=""),
        category: str = Form(default="general"),
        scope: str = Form(default="personal"),
        x_api_key: Optional[str] = Header(default=None),
    ):
        actor = await tenant_manager.authenticate(x_api_key)
        pool = get_pool_fn()
        if not pool:
            raise HTTPException(status_code=503, detail="Database RAG belum siap.")

        raw = await file.read()
        if len(raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Ukuran file maksimal 5 MB.")

        fname = (file.filename or "dokumen.txt").strip()
        lower = fname.lower()
        if lower.endswith(".pdf"):
            reader = PdfReader(io.BytesIO(raw))
            text = "\n\n".join((page.extract_text() or "") for page in reader.pages)
        elif lower.endswith((".txt", ".md", ".csv", ".json", ".yaml", ".yml")):
            text = raw.decode("utf-8", errors="ignore")
        else:
            raise HTTPException(status_code=400, detail="Format didukung: .pdf, .md, .txt, .csv, .json, .yaml.")

        chunks = _chunk_text(text)
        if not chunks:
            raise HTTPException(status_code=400, detail="Dokumen tidak mengandung teks yang dapat diekstrak.")
        chunks = chunks[:80]

        vecs = await _embed_texts(mcp_base_url, mcp_token, chunks)
        if len(vecs) != len(chunks):
            raise HTTPException(status_code=502, detail="Gagal membuat embedding dokumen di mcp-hub.")

        owner_id = "global" if (actor.policy.can_ingest_rag and scope == "global") else actor.user_id
        doc_title = title.strip() or fname

        async with pool.acquire() as conn:
            async with conn.transaction():
                doc_id = await conn.fetchval(
                    """
                    INSERT INTO knowledge_documents (owner_id, source, title, category)
                    VALUES ($1, $2, $3, $4)
                    RETURNING id
                    """,
                    owner_id,
                    fname,
                    doc_title,
                    category.strip() or "general",
                )
                for idx, (chunk, vec) in enumerate(zip(chunks, vecs)):
                    v_str = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
                    await conn.execute(
                        """
                        INSERT INTO knowledge_chunks (document_id, chunk_index, content, embedding)
                        VALUES ($1, $2, $3, $4::vector)
                        """,
                        doc_id,
                        idx,
                        chunk,
                        v_str,
                    )
        return {"id": doc_id, "title": doc_title, "owner_id": owner_id, "chunks": len(chunks)}

    @router.delete("/v1/knowledge/documents/{doc_id}")
    async def delete_document(doc_id: int, x_api_key: Optional[str] = Header(default=None)):
        actor = await tenant_manager.authenticate(x_api_key)
        pool = get_pool_fn()
        if not pool:
            raise HTTPException(status_code=503, detail="Database RAG belum siap.")
        async with pool.acquire() as conn:
            row = await conn.fetchrow("SELECT owner_id FROM knowledge_documents WHERE id = $1", doc_id)
            if not row:
                raise HTTPException(status_code=404, detail="Dokumen tidak ditemukan.")
            if actor.role != "admin" and row["owner_id"] != actor.user_id:
                raise HTTPException(status_code=403, detail="Tidak diizinkan menghapus dokumen global atau milik user lain.")
            await conn.execute("DELETE FROM knowledge_documents WHERE id = $1", doc_id)
        return {"deleted": True, "id": doc_id}

    return router
