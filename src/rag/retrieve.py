"""The only code that reads passages to answer a question (ADR 001).

It filters by tenant and the user's current roles itself. Row-level security filters the
same things again underneath, so one missing filter does not leak.

    uv run --env-file .env python -m rag.retrieve demo-bank "your question"
"""

import json
import os
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from uuid import UUID

import httpx
import psycopg

from rag import seed
from rag.ingest import DIMENSIONS, MODEL, URL

TOP_K = 10


@dataclass(frozen=True)
class Passage:
    chunk_id: UUID
    source_id: str
    title: str
    source_url: str | None
    version_ended_on: date | None
    ordinal: int
    text: str
    distance: float  # cosine: 0 is identical
    source_downloaded_on: date | None = None


class EmbeddingUnavailable(Exception):
    """The question could not be embedded. The message holds no question text or key."""


def embed_question(question: str) -> list[float]:
    """One quick attempt: a person is waiting, unlike during ingest."""
    key = os.environ.get("VOYAGE_API_KEY", "").strip()
    if not key or not key.isascii():
        raise EmbeddingUnavailable("VOYAGE_API_KEY is missing or invalid")
    try:
        response = httpx.post(
            URL,
            headers={"Authorization": f"Bearer {key}"},
            json={
                "input": [question],
                "model": MODEL,
                "input_type": "query",
                "truncation": False,
                "output_dimension": DIMENSIONS,
            },
            timeout=10,
        )
    except httpx.TransportError:
        raise EmbeddingUnavailable("search service unreachable") from None
    if response.status_code == 429:
        raise EmbeddingUnavailable("search is busy (rate limit): try again in a minute")
    if response.status_code != 200:
        raise EmbeddingUnavailable(f"search service returned {response.status_code}")
    return response.json()["data"][0]["embedding"]


# (SELECT ...) and EXISTS rather than joins to the grant tables: a passage granted to two
# of the user's roles must still appear once.
_SEARCH = """
SELECT c.id, d.source_id, d.title, d.source_url, d.version_ended_on, c.ordinal, c.text,
       c.embedding <=> %(question)s::vector AS distance, d.source_downloaded_on
FROM chunks c
JOIN documents d ON d.tenant_id = c.tenant_id AND d.id = c.document_id
WHERE c.tenant_id = %(tenant)s
  AND c.embed_model = %(model)s
  AND EXISTS (
      SELECT 1
      FROM document_roles dr
      JOIN user_roles ur ON ur.tenant_id = dr.tenant_id AND ur.role_id = dr.role_id
      WHERE dr.tenant_id = c.tenant_id
        AND dr.document_id = c.document_id
        AND ur.user_id = %(user)s
  )
ORDER BY distance, c.id
LIMIT %(k)s
"""


def retrieve(
    conn: psycopg.Connection, tenant_id: UUID, user_id: UUID, question: list[float], k: int = TOP_K
) -> list[Passage]:
    """The k nearest passages this user may read now. Exact search (ADR 002).

    tenant_id and user_id must come from authenticate(), never from the request.
    """
    if not isinstance(tenant_id, UUID) or not isinstance(user_id, UUID):
        # Without this, a missing ID would look like an honest "no evidence".
        raise TypeError("retrieve needs a tenant ID and a user ID")
    with conn.transaction():
        conn.execute(
            "SELECT set_config('app.tenant_id', %s, true), set_config('app.user_id', %s, true)",
            (str(tenant_id), str(user_id)),
        )
        rows = conn.execute(
            _SEARCH,
            {
                "tenant": tenant_id,
                "user": user_id,
                "question": str(question),
                "model": MODEL,
                "k": k,
            },
        ).fetchall()
    return [Passage(*row) for row in rows]


def demo_users(conn: psycopg.Connection, tenant: str) -> list[tuple[str, UUID, UUID]]:
    """(name, tenant_id, user_id) for each synthetic user, logged in with their token."""
    tokens = json.loads(Path("data/tokens.json").read_text())
    users = []
    for name, token in tokens.items():
        if not name.startswith(f"{tenant}/"):
            continue
        who = conn.execute(
            "SELECT * FROM authenticate(%s)", (seed.token_hash(token),)
        ).fetchone()
        if who is None:
            raise SystemExit("token not recognised: run rag.seed again")
        users.append((name, *who))
    if not users:
        raise SystemExit(f"no users for tenant {tenant}")
    return users


def main() -> None:
    """Show which passages each demo user of a tenant gets for one question."""
    if len(sys.argv) != 3:
        raise SystemExit('usage: python -m rag.retrieve <tenant> "question"')
    tenant, question = sys.argv[1:]
    try:
        vector = embed_question(question)
    except EmbeddingUnavailable as error:
        raise SystemExit(str(error)) from None
    url = os.environ.get("DATABASE_APP_URL", seed.DEV_DB + " user=app")
    with psycopg.connect(url, autocommit=True) as conn:
        for name, tenant_id, user_id in demo_users(conn, tenant):
            print(f"===== {name}")
            for passage in retrieve(conn, tenant_id, user_id, vector, k=3):
                print(f"  {passage.distance:.3f} {passage.source_id} #{passage.ordinal}: "
                      f"{' '.join(passage.text.split())[:150]}")


if __name__ == "__main__":
    main()
