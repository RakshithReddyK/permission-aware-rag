"""The API against a real Postgres. Embedding and model calls are faked: no network."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import date

import psycopg
import pytest
from anthropic.types import Message
from fastapi.testclient import TestClient
from psycopg_pool import PoolTimeout
from test_retrieve import BANK_DOCS, INSURER_DOCS, QUESTION, _doc, _embed

from rag import answer, api, ingest, retrieve, seed, tracing


class Model:
    """Cites the first passage it is sent, so the citation shows what was retrieved."""

    def __init__(self) -> None:
        self.messages, self.calls, self.stop = self, 0, "end_turn"

    def create(self, **kwargs: object) -> Message:
        self.calls += 1
        cite = {
            "type": "search_result_location", "search_result_index": 0,
            "start_block_index": 0, "end_block_index": 1,
            "cited_text": "x", "source": "x", "title": "x",
        }
        return Message.model_validate(
            {
                "id": "m", "type": "message", "role": "assistant", "model": answer.MODEL,
                "content": [{"type": "text", "text": "Claim.", "citations": [cite]}],
                "stop_reason": self.stop, "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        )


@pytest.fixture
def model() -> Model:
    return Model()


@pytest.fixture
def tokens(pg: str) -> Iterator[dict[str, str]]:
    with (
        psycopg.connect(f"{pg} user=postgres", autocommit=True) as admin,
        psycopg.connect(f"{pg} user=ingest", autocommit=True) as writer,
    ):
        issued = seed.seed_identities(admin)
        demo = [seed.stable_id(seed.INSURER), seed.stable_id(seed.BANK)]
        clean = "DELETE FROM documents WHERE tenant_id = ANY(%s)"
        admin.execute(clean, (demo,))
        for tenant, docs in ((seed.INSURER, INSURER_DOCS), (seed.BANK, BANK_DOCS)):
            # Only the insurer's documents come from a dated export.
            day = date(2026, 12, 22) if tenant == seed.INSURER else None
            documents = [replace(_doc(*d), source_downloaded_on=day) for d in docs.items()]
            ingest.ingest_tenant(writer, tenant, documents, _embed)
        yield {name.split("/")[1]: token for name, token in issued.items()}
        admin.execute(clean, (demo,))


@pytest.fixture
def http(pg: str, model: Model, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DATABASE_APP_URL", f"{pg} user=app")
    monkeypatch.setattr(answer, "make_client", lambda: model)
    monkeypatch.setattr(tracing, "make_client", lambda: None)  # tests never send traces
    monkeypatch.setattr(retrieve, "embed_question", lambda question: QUESTION)
    with TestClient(api.app) as client:
        yield client


def post(http: TestClient, token: str | None, **body: object) -> object:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return http.post("/ask", json=body or {"question": "q?"}, headers=headers)


def sources(reply: object) -> list[str]:
    return [c["source_id"] for s in reply.json()["segments"] for c in s["citations"]]


def test_two_users_get_different_sources(http: TestClient, tokens: dict) -> None:
    # One pool serves both, so this also shows no identity is left behind on a connection.
    for role, expected in [
        ("equipment_coordinator", "wheelchair"),
        ("pharmacy_reviewer", "drug"),
        ("equipment_coordinator", "wheelchair"),
        ("customer_service", "bank-business"),
    ]:
        reply = post(http, tokens[role])
        assert reply.status_code == 200
        assert sources(reply) == [expected]


@pytest.mark.parametrize("token", [None, "wrong"])
def test_no_valid_token_costs_nothing(
    http: TestClient, tokens: dict, model: Model, token: str | None
) -> None:
    assert post(http, token).status_code == 401
    assert model.calls == 0


@pytest.mark.parametrize(
    "body", [{"question": "  "}, {"question": "x" * 2001}, {"question": "q", "user_id": "u"}]
)
def test_bad_requests_are_rejected(http: TestClient, tokens: dict, body: dict) -> None:
    assert post(http, tokens["analyst"], **body).status_code == 422


def test_reply_hides_internals_and_refusal_reason(
    http: TestClient, tokens: dict, model: Model
) -> None:
    model.stop = "refusal"
    reply = post(http, tokens["analyst"]).json()
    assert reply == {
        "refused": True,
        "segments": [{"text": answer.REFUSAL, "citations": []}],
        "cms_export_downloaded": None,
    }


def test_outage_is_503_not_a_refusal(
    http: TestClient, tokens: dict, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    model.stop = "max_tokens"
    failed = post(http, tokens["analyst"])
    assert (failed.status_code, "max_tokens" in failed.text) == (503, False)

    def busy(question: str) -> list[float]:
        raise retrieve.EmbeddingUnavailable("search is busy (rate limit): try again in a minute")

    monkeypatch.setattr(retrieve, "embed_question", busy)
    failed = post(http, tokens["analyst"])
    assert (failed.status_code, "busy" in failed.json()["detail"]) == (503, True)


def test_ended_version_is_in_the_citation(http: TestClient, tokens: dict) -> None:
    (cite,) = post(http, tokens["pharmacy_reviewer"]).json()["segments"][0]["citations"]
    assert cite["version_ended_on"] == "2020-01-01"


def test_export_date_comes_from_the_cited_document(http: TestClient, tokens: dict) -> None:
    assert post(http, tokens["equipment_coordinator"]).json()["cms_export_downloaded"] == "2026-12-22"
    assert post(http, tokens["analyst"]).json()["cms_export_downloaded"] is None


def test_database_outage_is_503(
    http: TestClient, tokens: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down() -> None:
        raise PoolTimeout("secret connection details")

    monkeypatch.setattr(api.app.state.pool, "connection", down)
    reply = post(http, tokens["analyst"])
    assert reply.status_code == 503 and "secret" not in reply.text


def test_ready_only_while_the_database_answers(
    http: TestClient, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert http.get("/readyz").json() == {"status": "ready"}

    def down(timeout: float | None = None) -> None:
        raise PoolTimeout("secret connection details")

    monkeypatch.setattr(api.app.state.pool, "connection", down)
    reply = http.get("/readyz")
    assert reply.status_code == 503 and "secret" not in reply.text
    assert model.calls == 0
