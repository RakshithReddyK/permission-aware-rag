"""POST /ask: a token in, a cited answer or a refusal out.

    uv run --env-file .env uvicorn rag.api:app

Who is asking comes only from the token, never from the request body. A database
connection is held to authenticate and to retrieve, never while a model is called.
Each request is one trace (rag.tracing).
"""

import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

from rag import answer, retrieve, seed, tracing


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    url = os.environ.get("DATABASE_APP_URL", seed.DEV_DB + " user=app")
    app.state.model = answer.make_client()
    app.state.tracer = tracing.make_client()
    with ConnectionPool(url, kwargs={"autocommit": True}, timeout=5) as pool:
        app.state.pool = pool
        yield
    if app.state.tracer:
        app.state.tracer.shutdown()  # sends what is still queued


app = FastAPI(title="Permission-aware RAG", lifespan=lifespan)
bearer = HTTPBearer(auto_error=False)


# Middleware, so that 401, 422 and 503 replies are traced too.
@app.middleware("http")
async def trace_request(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.url.path != "/ask":
        return await call_next(request)
    with tracing.observe(request.app.state.tracer or tracing.OFF, "ask") as root:
        request.state.trace = root
        response = await call_next(request)
        root.update(
            metadata={"status": response.status_code},
            level="ERROR" if response.status_code >= 500 else "DEFAULT",
        )
    return response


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
    cms_export_downloaded: date | None = None  # may lag the CMS website


def identity(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> tuple[UUID, UUID]:
    """(tenant_id, user_id) for the token."""
    who = None
    with tracing.observe(request.state.trace, "auth"):
        if credentials:
            with request.app.state.pool.connection() as conn:
                who = conn.execute(
                    "SELECT * FROM authenticate(%s)", (seed.token_hash(credentials.credentials),)
                ).fetchone()
    if who is None:
        raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"})
    request.state.trace.update(metadata={"tenant_id": str(who[0]), "user_id": str(who[1])})
    return who


# For Kubernetes: can this copy serve a request now? No login, no details, and no call to
# Voyage or Claude. A database error becomes the 503 above.
@app.get("/readyz")
def ready(request: Request) -> dict[str, str]:
    with request.app.state.pool.connection(timeout=1) as conn:
        conn.execute("SELECT 1")
    return {"status": "ready"}


def _usage(input_tokens: int, output_tokens: int) -> dict[str, Any]:
    return {
        "usage_details": {"input": input_tokens, "output": output_tokens},
        "cost_details": {
            "input": input_tokens * answer.PRICE_IN / 1_000_000,
            "output": output_tokens * answer.PRICE_OUT / 1_000_000,
        },
    }


# A plain def: FastAPI runs it in a thread, so the blocking calls do not stall the server.
@app.post("/ask")
def ask(
    body: Question, request: Request, who: Annotated[tuple[UUID, UUID], Depends(identity)]
) -> Reply:
    # A failure is a 503, never a refusal: "I can't answer" would be a false statement.
    root = request.state.trace
    try:
        with tracing.observe(root, "embed"):
            vector = retrieve.embed_question(body.question)
        with tracing.observe(root, "retrieve", as_type="retriever") as span:
            with request.app.state.pool.connection() as conn:
                passages = retrieve.retrieve(conn, *who, vector)
            chunk_ids = [str(p.chunk_id) for p in passages]
            span.update(metadata={"count": len(chunk_ids), "chunk_ids": chunk_ids})
        with tracing.observe(
            root,
            "answer",
            as_type="generation",
            model=answer.MODEL,
            model_parameters={"effort": "low"},
            version=answer.PROMPT_VERSION,
            metadata={"tenant_id": str(who[0]), "prompt_version": answer.PROMPT_VERSION},
        ) as span:
            try:
                result = answer.answer(body.question, passages, request.app.state.model)
            except answer.AnswerFailed as error:
                span.update(
                    metadata={"error": str(error)},
                    **_usage(error.input_tokens, error.output_tokens),
                )
                raise
            span.update(
                metadata={
                    "outcome": result.reason or "answered",
                    "citations_returned": result.citations_returned,
                    "citations_rejected": result.citations_rejected,
                },
                **_usage(result.input_tokens, result.output_tokens),
            )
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
    return Reply(
        refused=result.refused,
        segments=segments,
        cms_export_downloaded=result.source_downloaded_on,
    )
