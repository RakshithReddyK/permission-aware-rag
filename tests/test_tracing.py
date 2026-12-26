"""What leaves the machine in a trace, checked on the exported spans. Nothing is sent."""

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from psycopg_pool import PoolTimeout
from test_api import Model, http, model, post, tokens  # noqa: F401  (fixtures)

from rag import answer, api, retrieve, tracing

QUESTION_TEXT = "zebra question that must stay here"
# The test documents use their source ID as title and passage text.
DOCUMENT_TEXT = ("example.invalid", "wheelchair", "drug", "bank-business", "uncategorised")
make_client = tracing.make_client  # before the API fixture replaces it


@pytest.fixture
def exported(http: TestClient, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    exporter = InMemorySpanExporter()
    # The SDK caches clients by public key, so each test needs its own.
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", f"pk-test-{uuid4()}")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://127.0.0.1:9")
    client = make_client(exporter)
    monkeypatch.setattr(api.app.state, "tracer", client)

    def spans() -> dict[str, ReadableSpan]:
        client.flush()
        found = exporter.get_finished_spans()
        assert len({s.name for s in found}) == len(found), "one trace, one span per step"
        return {s.name: s for s in found}

    yield spans
    client.shutdown()


def dump(spans: dict) -> str:
    return "".join(
        f"{s.name}{dict(s.attributes)}{[(e.name, dict(e.attributes)) for e in s.events]}"
        f"{s.status.description}"
        for s in spans.values()
    )


def assert_no_text(spans: dict, *secrets: str) -> None:
    text = dump(spans)
    for secret in (QUESTION_TEXT, "Claim.", *DOCUMENT_TEXT, *secrets):
        assert secret not in text


def meta(span: ReadableSpan, key: str) -> object:
    return json.loads(span.attributes[f"langfuse.observation.metadata.{key}"])


def test_answered_request(exported, http: TestClient, tokens: dict) -> None:  # noqa: F811
    reply = post(http, tokens["analyst"], question=QUESTION_TEXT)
    quote = reply.json()["segments"][0]["citations"][0]["quote"]
    spans = exported()
    assert set(spans) == {"ask", "auth", "embed", "retrieve", "answer"}
    root = spans["ask"].context
    assert spans["ask"].parent is None
    for name, span in spans.items():
        assert span.context.trace_id == root.trace_id
        assert name == "ask" or span.parent.span_id == root.span_id
    assert meta(spans["ask"], "status") == 200 and meta(spans["ask"], "tenant_id")
    assert meta(spans["retrieve"], "count") == 1 and meta(spans["retrieve"], "chunk_ids")
    generation = spans["answer"].attributes
    assert generation["langfuse.observation.model.name"] == answer.MODEL
    assert '"input": 1' in generation["langfuse.observation.usage_details"]
    assert meta(spans["answer"], "outcome") == "answered"
    assert meta(spans["answer"], "citations_returned") == 1
    assert_no_text(spans, quote, tokens["analyst"])


def test_all_ten_chunk_ids_are_kept(
    exported, http: TestClient, tokens: dict, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    found = [
        retrieve.Passage(uuid4(), "s", "t", None, None, n, "line", 0.1) for n in range(10)
    ]
    monkeypatch.setattr(retrieve, "retrieve", lambda *args: found)
    post(http, tokens["analyst"], question=QUESTION_TEXT)
    assert meta(exported()["retrieve"], "chunk_ids") == [str(p.chunk_id) for p in found]


def test_refusal_reason_and_rejected_citation(
    exported, http: TestClient, tokens: dict, model: Model, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(answer, "_citations", lambda *args: ())
    post(http, tokens["analyst"], question=QUESTION_TEXT)
    spans = exported()
    assert meta(spans["answer"], "outcome") == "no_valid_citation"
    assert meta(spans["answer"], "citations_rejected") == 1
    assert_no_text(spans, tokens["analyst"])


def test_failed_model_call_keeps_its_tokens(
    exported, http: TestClient, tokens: dict, model: Model  # noqa: F811
) -> None:
    model.stop = "max_tokens"
    assert post(http, tokens["analyst"], question=QUESTION_TEXT).status_code == 503
    spans = exported()
    assert '"output": 1' in spans["answer"].attributes["langfuse.observation.usage_details"]
    assert spans["answer"].attributes["langfuse.observation.level"] == "ERROR"
    assert meta(spans["ask"], "status") == 503
    assert_no_text(spans, tokens["analyst"])


def test_exception_message_never_leaves(
    exported, http: TestClient, tokens: dict, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def down() -> None:
        raise PoolTimeout("secret connection details")

    monkeypatch.setattr(api.app.state.pool, "connection", down)
    assert post(http, tokens["analyst"], question=QUESTION_TEXT).status_code == 503
    spans = exported()
    assert spans["auth"].attributes["langfuse.observation.status_message"] == "PoolTimeout"
    assert_no_text(spans, "secret connection details", tokens["analyst"])


def test_bad_token_is_traced_without_the_token(
    exported, http: TestClient, tokens: dict  # noqa: F811
) -> None:
    assert post(http, "wrong-token-value", question=QUESTION_TEXT).status_code == 401
    spans = exported()
    assert set(spans) == {"ask", "auth"} and meta(spans["ask"], "status") == 401
    assert_no_text(spans, "wrong-token-value")


def test_health_checks_are_not_traced(exported, http: TestClient) -> None:  # noqa: F811
    assert http.get("/readyz").status_code == 200
    assert exported() == {}


def test_no_keys_means_no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    assert make_client() is None
