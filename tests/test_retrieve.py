"""The retrieval module, with row-level security both on and off.

`app` has both layers. `norls` is a test-only role that skips RLS, so those runs prove the
module's own filter works alone. (test_rls.py proves RLS works without the filter.)
"""

from collections.abc import Iterator
from datetime import date
from uuid import UUID

import httpx
import psycopg
import pytest

from rag import ingest, retrieve, seed
from rag.sources import Document


def _vector(x: float, y: float) -> list[float]:
    return [x, y] + [0.0] * 1022


# Distance from QUESTION grows down this list: the narrow roles' documents are not nearest.
QUESTION = _vector(1, 0)
VECTORS = {
    "uncategorised": _vector(1, 0),
    "wheelchair": _vector(1, 0.5),
    "drug": _vector(1, 1),
    "bank-risk": _vector(1, 0),
    "bank-business": _vector(0, 1),
}
INSURER_DOCS = {
    "uncategorised": frozenset(),
    "wheelchair": frozenset({"Durable Medical Equipment"}),
    "drug": frozenset({"Drugs and Biologicals"}),
}
BANK_DOCS = {"bank-risk": frozenset({"Item 1A"}), "bank-business": frozenset({"Item 1"})}


def _doc(source_id: str, categories: frozenset[str]) -> Document:
    return Document(
        source_id=source_id, version=1, title=source_id, text=source_id,
        source_url=f"https://example.invalid/{source_id}", effective_on=None,
        version_ended_on=date(2020, 1, 1) if source_id == "drug" else None, categories=categories,
    )


def _embed(texts: list[str]) -> list[list[float]]:
    return [VECTORS[t.split("\n")[-1]] for t in texts]


@pytest.fixture
def users(pg: str) -> Iterator[dict[str, tuple[UUID, UUID]]]:
    with (
        psycopg.connect(f"{pg} user=postgres", autocommit=True) as admin,
        psycopg.connect(f"{pg} user=ingest", autocommit=True) as writer,
    ):
        admin.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'norls') THEN "
            "CREATE ROLE norls LOGIN BYPASSRLS; "
            "GRANT SELECT ON chunks, documents, document_roles, user_roles TO norls; "
            "END IF; END $$"
        )
        seed.seed_identities(admin)
        demo = [seed.stable_id(seed.INSURER), seed.stable_id(seed.BANK)]
        clean = "DELETE FROM documents WHERE tenant_id = ANY(%s)"
        admin.execute(clean, (demo,))
        for tenant, docs in ((seed.INSURER, INSURER_DOCS), (seed.BANK, BANK_DOCS)):
            ingest.ingest_tenant(writer, tenant, [_doc(*d) for d in docs.items()], _embed)
        yield {
            role: (seed.stable_id(tenant), seed.stable_id(tenant, "user", role))
            for tenant, roles in seed.TENANT_ROLES.items()
            for role in roles
        }
        admin.execute(clean, (demo,))


@pytest.fixture(params=["app", "norls"])
def conn(pg: str, request: pytest.FixtureRequest) -> Iterator[psycopg.Connection]:
    with psycopg.connect(f"{pg} user={request.param}", autocommit=True) as connection:
        yield connection


def found(conn: psycopg.Connection, who: tuple[UUID, UUID], k: int = 10) -> list[str]:
    return [p.source_id for p in retrieve.retrieve(conn, *who, QUESTION, k)]


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("claims_reviewer", ["uncategorised", "wheelchair", "drug"]),
        ("equipment_coordinator", ["wheelchair"]),
        ("pharmacy_reviewer", ["drug"]),
        ("risk_officer", ["bank-risk", "bank-business"]),
        ("customer_service", ["bank-business"]),
    ],
)
def test_each_user_gets_only_their_passages_nearest_first(
    users: dict, conn: psycopg.Connection, role: str, expected: list[str]
) -> None:
    assert found(conn, users[role]) == expected


def test_narrow_user_still_gets_a_result_when_nearer_ones_are_forbidden(
    users: dict, conn: psycopg.Connection
) -> None:
    assert found(conn, users["pharmacy_reviewer"], k=1) == ["drug"]


def test_user_id_with_another_tenants_id_gets_nothing(
    users: dict, conn: psycopg.Connection
) -> None:
    bank_tenant, _ = users["analyst"]
    _, insurer_user = users["claims_reviewer"]
    assert found(conn, (bank_tenant, insurer_user)) == []


def test_passage_in_two_of_a_users_roles_appears_once(
    users: dict, conn: psycopg.Connection, pg: str
) -> None:
    tenant, user = users["pharmacy_reviewer"]
    with psycopg.connect(f"{pg} user=postgres", autocommit=True) as admin:
        admin.execute(
            "INSERT INTO user_roles VALUES (%s, %s, %s)",
            (tenant, user, seed.stable_id(seed.INSURER, "role", "claims_reviewer")),
        )
    assert found(conn, (tenant, user)) == ["uncategorised", "wheelchair", "drug"]


def test_revoked_role_is_gone_on_the_next_request(
    users: dict, conn: psycopg.Connection, pg: str
) -> None:
    who = users["pharmacy_reviewer"]
    assert found(conn, who) == ["drug"]
    with psycopg.connect(f"{pg} user=postgres", autocommit=True) as admin:
        admin.execute("DELETE FROM user_roles WHERE tenant_id = %s AND user_id = %s", who)
    assert found(conn, who) == []


def test_passage_carries_link_and_retirement(users: dict, conn: psycopg.Connection) -> None:
    (passage,) = retrieve.retrieve(conn, *users["pharmacy_reviewer"], QUESTION)
    assert passage.version_ended_on == date(2020, 1, 1)
    assert passage.source_url == "https://example.invalid/drug"


@pytest.mark.parametrize("who", [(None, UUID(int=1)), (UUID(int=1), None), (UUID(int=1), "")])
def test_missing_identity_raises(conn: psycopg.Connection, who: tuple) -> None:
    with pytest.raises(TypeError, match="needs"):
        retrieve.retrieve(conn, *who, QUESTION)


def test_question_is_embedded_as_a_query(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: dict = {}

    def post(url: str, **kwargs: object) -> httpx.Response:
        sent.update(kwargs["json"])
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": QUESTION}]})

    monkeypatch.setattr(retrieve.httpx, "post", post)
    monkeypatch.setenv("VOYAGE_API_KEY", "sk-x")
    assert retrieve.embed_question("q") == QUESTION
    assert (sent["input_type"], sent["truncation"]) == ("query", False)


def test_rate_limit_fails_at_once_without_leaking(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def post(url: str, **kwargs: object) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, json={"detail": "sk-x secret question"})

    monkeypatch.setattr(retrieve.httpx, "post", post)
    monkeypatch.setenv("VOYAGE_API_KEY", "sk-x")
    with pytest.raises(retrieve.EmbeddingUnavailable, match="busy") as error:
        retrieve.embed_question("secret question")
    assert len(calls) == 1 and "sk-x" not in str(error.value)
    assert "secret" not in str(error.value)
