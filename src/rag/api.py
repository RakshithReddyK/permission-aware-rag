"""POST /ask: a token in, a cited answer or a refusal out.

    uv run --env-file .env uvicorn rag.api:app

Who is asking comes only from the token, never from the request body. A database
connection is held to authenticate and to retrieve, never while a model is called.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

from rag import answer, retrieve, seed
from rag.sources import cms


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    url = os.environ.get("DATABASE_APP_URL", seed.DEV_DB + " user=app")
    app.state.model = answer.make_client()
    with ConnectionPool(url, kwargs={"autocommit": True}, timeout=5) as pool:
        app.state.pool = pool
        yield


app = FastAPI(title="Permission-aware RAG", lifespan=lifespan)
bearer = HTTPBearer(auto_error=False)


# Database down or unreachable, including a pool timeout. Other database errors, such as
# missing context or permission, are bugs and stay a 500.
@app.exception_handler(psycopg.OperationalError)
def database_down(request: Request, error: psycopg.OperationalError) -> JSONResponse:
    return JSONResponse({"detail": "the database is unavailable: try again"}, status_code=503)


class Question(BaseModel):
    # forbid: a tenant or user ID in the body is an error, not something to ignore quietly.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000)


class Citation(BaseModel):
    source_id: str
    title: str
    url: str | None
    quote: str
    version_ended_on: date | None


class Segment(BaseModel):
    text: str
    citations: list[Citation]


class Reply(BaseModel):
    """Deliberately without the refusal reason, chunk IDs, tokens or cost."""

    refused: bool
    segments: list[Segment]
    cms_export_downloaded: str | None = None  # may lag the CMS website


def identity(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> tuple[UUID, UUID]:
    """(tenant_id, user_id) for the token."""
    who = None
    if credentials:
        with request.app.state.pool.connection() as conn:
            who = conn.execute(
                "SELECT * FROM authenticate(%s)", (seed.token_hash(credentials.credentials),)
            ).fetchone()
    if who is None:
        raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"})
    return who


# A plain def: FastAPI runs it in a thread, so the blocking calls do not stall the server.
@app.post("/ask")
def ask(
    body: Question, request: Request, who: Annotated[tuple[UUID, UUID], Depends(identity)]
) -> Reply:
    # A failure is a 503, never a refusal: "I can't answer" would be a false statement.
    try:
        vector = retrieve.embed_question(body.question)
        with request.app.state.pool.connection() as conn:
            passages = retrieve.retrieve(conn, *who, vector)
        result = answer.answer(body.question, passages, request.app.state.model)
    except retrieve.EmbeddingUnavailable as error:
        raise HTTPException(503, str(error)) from None
    except answer.AnswerFailed:
        raise HTTPException(503, "the answer service failed: try again") from None
    segments = [
        Segment(
            text=segment.text,
            citations=[
                Citation(
                    source_id=c.source_id,
                    title=c.title,
                    url=c.url,
                    quote=c.quote,
                    version_ended_on=c.version_ended_on,
                )
                for c in segment.citations
            ],
        )
        for segment in result.segments
    ]
    from_cms = any(c.source_id.startswith("ncd-") for s in segments for c in s.citations)
    return Reply(
        refused=result.refused,
        segments=segments,
        cms_export_downloaded=cms.data_as_of() if from_cms else None,
    )
