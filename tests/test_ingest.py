"""Chunking and ingest, with a fake embedder: no network."""

import hashlib
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import date

import httpx
import psycopg
import pytest

from rag import ingest, seed
from rag.sources import Document


def _doc(source_id: str, text: str, *categories: str) -> Document:
    return Document(
        source_id=source_id, version=1, title=f"Title {source_id}", text=text,
        source_url="https://example.invalid", effective_on=None, version_ended_on=None,
        categories=frozenset(categories or ["Drugs and Biologicals"]),
    )


class Fake:
    def __init__(self) -> None:
        self.inputs: list[str] = []

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.inputs += texts
        return [_vector(t) for t in texts]


def _vector(text: str) -> list[float]:
    """Different per text, so a passage stored with another one's vector is caught."""
    return [float(int(hashlib.sha256(text.encode()).hexdigest()[:5], 16))] + [0.0] * 1023


@pytest.fixture
def db(pg: str) -> Iterator[tuple[psycopg.Connection, psycopg.Connection, dict[str, str]]]:
    with (
        psycopg.connect(f"{pg} user=postgres", autocommit=True) as admin,
        psycopg.connect(f"{pg} user=ingest", autocommit=True) as conn,
    ):
        clean = "DELETE FROM documents WHERE tenant_id = ANY(%s)"
        demo = [seed.stable_id(seed.INSURER), seed.stable_id(seed.BANK)]
        tokens = seed.seed_identities(admin)
        admin.execute(clean, (demo,))
        yield admin, conn, tokens
        admin.execute(clean, (demo,))


def seen(pg: str, token: str) -> list[str]:
    """Passages the token's user can read through the app role."""
    with psycopg.connect(f"{pg} user=app", autocommit=True) as app, app.transaction():
        who = app.execute("SELECT * FROM authenticate(%s)", (seed.token_hash(token),)).fetchone()
        app.execute(
            "SELECT set_config('app.tenant_id', %s, true), set_config('app.user_id', %s, true)",
            (str(who[0]), str(who[1])),
        )
        return [r[0] for r in app.execute("SELECT text FROM chunks ORDER BY text")]


def test_chunk_keeps_every_line_and_labels_with_numbers() -> None:
    lines = [f"line{i} " + "word " * 40 for i in range(20)] + ["label", "1 2 3"]
    lines += ["huge. " * 900]
    chunks = ingest.chunk("\n".join(lines))
    assert all(len(c.split()) <= 420 for c in chunks)
    assert not any(ingest.NUMBERS_ONLY.fullmatch(c.split("\n")[0]) for c in chunks)
    joined = "\n".join(chunks)
    assert all(f"line{i} " in joined for i in range(20))
    assert joined.count("huge.") >= 900
    assert any("label\n1 2 3" in c for c in chunks)


def test_rerun_embeds_nothing_and_title_goes_to_the_embedding_only(db: tuple, pg: str) -> None:
    _, conn, tokens = db
    docs, fake = [_doc("a", "alpha"), _doc("b", "beta")], Fake()
    ingest.ingest_tenant(conn, seed.INSURER, docs, fake)
    assert fake.inputs == ["Title a\nalpha", "Title b\nbeta"]
    assert seen(pg, tokens[f"{seed.INSURER}/claims_reviewer"]) == ["alpha", "beta"]

    again = Fake()
    result = ingest.ingest_tenant(conn, seed.INSURER, docs, again)
    assert again.inputs == [] and result == {"embedded": 0, "unchanged": 2, "deleted": 0}


def test_newer_download_updates_the_date_without_embedding(db: tuple) -> None:
    admin, conn, _ = db
    for day in (date(2026, 12, 1), date(2026, 12, 22)):
        fake = Fake()
        doc = replace(_doc("a", "alpha"), source_downloaded_on=day)
        ingest.ingest_tenant(conn, seed.INSURER, [doc], fake)
    stored = admin.execute(
        "SELECT source_downloaded_on FROM documents WHERE source_id = 'a' AND tenant_id = %s",
        (seed.stable_id(seed.INSURER),),
    ).fetchone()
    assert (stored, fake.inputs) == ((date(2026, 12, 22),), [])


def test_each_passage_keeps_its_own_vector(db: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    admin, conn, _ = db
    monkeypatch.setattr(ingest, "BATCH_CHARS", 3_000)  # "big" needs several requests
    big = "\n".join(f"big{i} " + "word " * 100 for i in range(30))
    docs = [_doc("a", "alpha"), _doc("big", big), _doc("c", "gamma"), _doc("d", "delta")]
    ingest.ingest_tenant(conn, seed.INSURER, docs, Fake())
    rows = admin.execute(
        "SELECT d.title, c.text, c.embedding::text FROM chunks c "
        "JOIN documents d ON d.id = c.document_id WHERE c.tenant_id = %s",
        (seed.stable_id(seed.INSURER),),
    ).fetchall()
    assert len(rows) > 10
    for title, passage, stored in rows:
        assert json.loads(stored) == _vector(f"{title}\n{passage}")


def test_changed_and_dropped_documents_leave_no_old_passages(db: tuple, pg: str) -> None:
    _, conn, tokens = db
    ingest.ingest_tenant(conn, seed.INSURER, [_doc("a", "alpha"), _doc("b", "beta")], Fake())
    ingest.ingest_tenant(conn, seed.BANK, [_doc("x", "bank", "Item 1")], Fake())
    result = ingest.ingest_tenant(conn, seed.INSURER, [_doc("a", "alpha two")], Fake())
    assert result["deleted"] == 1
    assert seen(pg, tokens[f"{seed.INSURER}/claims_reviewer"]) == ["alpha two"]
    assert seen(pg, tokens[f"{seed.BANK}/analyst"]) == ["bank"]


def test_document_without_passages_is_embedded(db: tuple) -> None:
    _, conn, _ = db
    doc = _doc("a", "alpha")
    seed.load_documents(conn, seed.INSURER, [(doc, seed.roles_for(doc, seed.INSURER))])
    assert ingest.ingest_tenant(conn, seed.INSURER, [doc], Fake())["embedded"] == 1


def test_failed_embedding_keeps_old_text_but_revokes_at_once(db: tuple, pg: str) -> None:
    admin, conn, tokens = db
    ingest.ingest_tenant(conn, seed.INSURER, [_doc("a", "alpha")], Fake())

    def broken(texts: list[str]) -> list[list[float]]:
        raise RuntimeError("down")

    newer = replace(_doc("a", "secret", "Durable Medical Equipment"), version=2)
    with pytest.raises(RuntimeError):
        ingest.ingest_tenant(conn, seed.INSURER, [newer], broken)
    assert seen(pg, tokens[f"{seed.INSURER}/claims_reviewer"]) == ["alpha"]
    assert seen(pg, tokens[f"{seed.INSURER}/pharmacy_reviewer"]) == []
    assert admin.execute("SELECT version FROM documents WHERE source_id = 'a'").fetchone() == (1,)


def test_empty_source_deletes_nothing(db: tuple) -> None:
    with pytest.raises(ValueError):
        ingest.ingest_tenant(db[1], seed.INSURER, [], Fake())


def _responses(monkeypatch: pytest.MonkeyPatch, *statuses: int) -> list[int]:
    calls: list[int] = []

    def post(*args: object, **kwargs: object) -> httpx.Response:
        calls.append(status := statuses[len(calls)])
        data = [{"index": i, "embedding": [float(i)] * 1024} for i in (1, 0)]  # out of order
        body = {"data": data, "usage": {"total_tokens": 1}}
        return httpx.Response(status, json=body if status == 200 else {"detail": "bad key sk-x"})

    monkeypatch.setattr(ingest.httpx, "post", post)
    monkeypatch.setattr(ingest.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("VOYAGE_API_KEY", "sk-x")
    return calls


def test_voyage_retries_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _responses(monkeypatch, 429, 503, 200)
    assert [v[0] for v in ingest.voyage(["t", "u"])] == [0.0, 1.0]
    assert calls == [429, 503, 200]


def test_voyage_stops_on_bad_key_without_printing_it(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _responses(monkeypatch, 401)
    with pytest.raises(SystemExit) as error:
        ingest.voyage(["t"])
    assert calls == [401] and "sk-x" not in str(error.value)
