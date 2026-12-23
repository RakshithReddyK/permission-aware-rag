"""Chunk, embed and store documents. Safe to re-run: unchanged documents are skipped.

    infra/dev-db.sh && uv run python -m rag.seed     # once
    uv run --env-file .env python -m rag.ingest            # --refresh: new CMS data
"""

import os
import re
import sys
import time
from collections.abc import Callable

import httpx
import psycopg

from rag import seed
from rag.sources import Document, cms, sec

MODEL, DIMENSIONS = "voyage-4", 1024
URL = "https://api.voyageai.com/v1/embeddings"
CHUNK_WORDS, OVERLAP_WORDS = 350, 50
# Kept small: a request bigger than the per-minute token limit fails on every retry, and
# number tables can need one token for every two characters or less.
BATCH_CHARS = 12_000
ATTEMPTS = 30  # about half an hour of waiting on one request
NUMBERS_ONLY = re.compile(r"[\s$%()\d.,\-–—]+")

Embed = Callable[[list[str]], list[list[float]]]


def _pieces(line: str) -> list[str]:
    """A line longer than a chunk is cut at sentence ends, or between words if it must."""
    if len(line.split()) <= CHUNK_WORDS:
        return [line]
    pieces, current = [], []
    for sentence in re.split(r"(?<=[.;:]) ", line):
        words = sentence.split()
        if current and len(current) + len(words) > CHUNK_WORDS:
            pieces.append(" ".join(current))
            current = []
        current += words
        while len(current) > CHUNK_WORDS:
            pieces.append(" ".join(current[:CHUNK_WORDS]))
            current = current[CHUNK_WORDS:]
    return pieces + ([" ".join(current)] if current else [])


def chunk(text: str) -> list[str]:
    """Pack whole lines into passages of about CHUNK_WORDS, repeating a few lines between them."""
    chunks: list[str] = []
    current: list[str] = []
    words = 0
    for line in (piece for raw in text.split("\n") for piece in _pieces(raw)):
        size = len(line.split())
        # A line of bare numbers never starts a chunk: its label is on the line above.
        if current and words + size > CHUNK_WORDS and not NUMBERS_ONLY.fullmatch(line):
            chunks.append("\n".join(current))
            tail: list[str] = []
            for previous in reversed(current):
                if sum(len(t.split()) for t in [previous, *tail]) > OVERLAP_WORDS:
                    break
                tail.insert(0, previous)
            while tail and NUMBERS_ONLY.fullmatch(tail[0]):
                tail.pop(0)
            current, words = tail, sum(len(t.split()) for t in tail)
        current.append(line)
        words += size
    return chunks + (["\n".join(current)] if current else [])


def voyage(texts: list[str]) -> list[list[float]]:
    """Embed document passages, waiting out rate limits and server errors."""
    key = os.environ.get("VOYAGE_API_KEY", "").strip()
    if not key or not key.isascii():
        raise SystemExit("VOYAGE_API_KEY is missing or invalid in .env")
    body = {
        "input": texts,
        "model": MODEL,
        "input_type": "document",
        "truncation": False,
        "output_dimension": DIMENSIONS,
    }
    for attempt in range(ATTEMPTS):
        try:
            response = httpx.post(
                URL, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=120
            )
        except httpx.TransportError:
            response = None
        if response is not None and response.status_code == 200:
            data = sorted(response.json()["data"], key=lambda item: item["index"])
            vectors = [item["embedding"] for item in data]
            if len(vectors) != len(texts) or any(len(v) != DIMENSIONS for v in vectors):
                raise SystemExit("Voyage returned the wrong number or size of embeddings")
            print(f"  embedded {len(texts)} passages, {response.json()['usage']['total_tokens']}"
                  " tokens", flush=True)
            return vectors
        status = response.status_code if response is not None else "no response"
        detail = response.text[:300].replace(key, "***") if response is not None else ""
        if response is not None and response.status_code != 429 and response.status_code < 500:
            raise SystemExit(f"Voyage {status}: {detail}")
        retry_after = response.headers.get("retry-after", "") if response is not None else ""
        wait = int(retry_after) if retry_after.isdigit() else min(60, 5 * 2**attempt)
        size = sum(map(len, texts))
        print(f"  Voyage {status} on {size} characters; waiting {wait}s. {detail}", flush=True)
        time.sleep(wait)
    raise SystemExit(f"Voyage kept failing ({status}). {detail}\nFinished documents are kept.")


def _embed_input(title: str, passage: str) -> str:
    return passage if passage.startswith(title) else f"{title}\n{passage}"


def _batches(texts: list[str]) -> list[list[str]]:
    batches: list[list[str]] = [[]]
    for text in texts:
        if batches[-1] and sum(map(len, batches[-1])) + len(text) > BATCH_CHARS:
            batches.append([])
        batches[-1].append(text)
    return batches


def _set_tenant(conn: psycopg.Connection, tenant: str) -> None:
    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(seed.stable_id(tenant)),))


def _store(
    conn: psycopg.Connection, tenant: str, doc: Document, passages: list[str],
    vectors: list[list[float]],
) -> None:
    """One transaction: metadata, grants and passages change together or not at all."""
    tenant_id = seed.stable_id(tenant)
    with conn.transaction():
        seed.load_documents(conn, tenant, [(doc, seed.roles_for(doc, tenant))])
        (document_id,) = conn.execute(
            "SELECT id FROM documents WHERE tenant_id = %s AND source_id = %s",
            (tenant_id, doc.source_id),
        ).fetchone()
        conn.execute(
            "DELETE FROM chunks WHERE tenant_id = %s AND document_id = %s",
            (tenant_id, document_id),
        )
        for ordinal, (passage, vector) in enumerate(zip(passages, vectors, strict=True)):
            conn.execute(
                "INSERT INTO chunks (tenant_id, document_id, ordinal, text, embedding, "
                "embed_model, embed_dim) VALUES (%s, %s, %s, %s, %s::vector, %s, %s)",
                (tenant_id, document_id, ordinal, passage, str(vector), MODEL, DIMENSIONS),
            )


def ingest_tenant(
    conn: psycopg.Connection, tenant: str, documents: list[Document], embed: Embed = voyage
) -> dict[str, int]:
    """Make the tenant's stored documents match `documents`, which must be the full set."""
    if not documents:
        raise ValueError(f"no documents for {tenant}: refusing to delete everything")
    tenant_id = seed.stable_id(tenant)
    with conn.transaction():
        _set_tenant(conn, tenant)
        deleted = conn.execute(
            "DELETE FROM documents WHERE tenant_id = %s AND NOT source_id = ANY(%s)",
            (tenant_id, [d.source_id for d in documents]),
        ).rowcount
        # Revocations apply now, not after what may be an hour of embedding.
        for doc in documents:
            allowed = [seed.stable_id(tenant, "role", r) for r in seed.roles_for(doc, tenant)]
            conn.execute(
                "DELETE FROM document_roles dr USING documents d WHERE d.tenant_id = dr.tenant_id "
                "AND d.id = dr.document_id AND d.tenant_id = %s AND d.source_id = %s "
                "AND NOT dr.role_id = ANY(%s)",
                (tenant_id, doc.source_id, allowed),
            )
        stored = {
            source_id: (title, passages, models)
            for source_id, title, passages, models in conn.execute(
                "SELECT d.source_id, d.title, array_agg(c.text ORDER BY c.ordinal), "
                "array_agg(DISTINCT c.embed_model) FROM documents d JOIN chunks c "
                "ON c.tenant_id = d.tenant_id AND c.document_id = d.id "
                "WHERE d.tenant_id = %s GROUP BY d.source_id, d.title",
                (tenant_id,),
            )
        }

    unchanged, changed = [], []
    for doc in documents:
        passages = chunk(doc.text)
        if stored.get(doc.source_id) == (doc.title, passages, [MODEL]):
            unchanged.append(doc)
        else:
            changed.append((doc, passages))
    seed.load_documents(conn, tenant, [(d, seed.roles_for(d, tenant)) for d in unchanged])

    # Small documents share requests; each document is committed as soon as it is embedded.
    group: list[tuple[Document, list[str]]] = []
    for position, (doc, passages) in enumerate(changed):
        group.append((doc, passages))
        inputs = [_embed_input(d.title, p) for d, ps in group for p in ps]
        if sum(map(len, inputs)) < BATCH_CHARS and position < len(changed) - 1:
            continue
        vectors = [vector for batch in _batches(inputs) for vector in embed(batch)]
        for member, member_passages in group:
            count = len(member_passages)
            _store(conn, tenant, member, member_passages, vectors[:count])
            vectors = vectors[count:]
        group = []
        print(f"{tenant}: {position + 1} of {len(changed)} documents stored", flush=True)
    return {"embedded": len(changed), "unchanged": len(unchanged), "deleted": deleted}


def parse_sources(refresh: bool = False) -> dict[str, list[Document]]:
    if missing := [t for t in sec.FILERS if not (sec.DIRECTORY / f"{t}.htm").exists()]:
        raise SystemExit(f"Missing filings {missing}: run python -m rag.sources.sec first")
    return {
        seed.INSURER: cms.parse(cms.download(refresh=refresh)),
        seed.BANK: [document for ticker in sec.FILERS for document in sec.parse(ticker)],
    }


def main() -> None:
    if sys.argv[1:] not in ([], ["--refresh"]):
        raise SystemExit("usage: python -m rag.ingest [--refresh]")
    sources = parse_sources(refresh=bool(sys.argv[1:]))  # everything parses before anything changes
    url = os.environ.get("DATABASE_INGEST_URL", seed.DEV_DB + " user=ingest")
    with psycopg.connect(url, autocommit=True) as conn:
        for tenant, documents in sources.items():
            result = ingest_tenant(conn, tenant, documents)
            if tenant == seed.INSURER:
                cms.mark_loaded()
            with conn.transaction():
                _set_tenant(conn, tenant)
                (stored, passages) = conn.execute(
                    "SELECT count(DISTINCT document_id), count(*) FROM chunks"
                ).fetchone()
            print(f"{tenant}: {stored} documents, {passages} passages ({result})")


if __name__ == "__main__":
    main()
