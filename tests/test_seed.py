"""Seeding against a real Postgres, with made-up documents."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import date

import psycopg
import pytest

from rag import seed
from rag.sources import Document


def _doc(source_id: str, *categories: str) -> Document:
    return Document(
        source_id=source_id, version=1, title=source_id, text="made up",
        source_url="https://example.invalid/" + source_id, effective_on=date(2020, 1, 1),
        version_ended_on=None, categories=frozenset(categories),
    )


DOCS = [
    _doc("drug", "Drugs and Biologicals"),
    _doc("wheelchair", "Durable Medical Equipment"),
    _doc("uncategorised"),
]


@pytest.fixture
def db(pg: str) -> Iterator[tuple[psycopg.Connection, psycopg.Connection, psycopg.Connection]]:
    with (
        psycopg.connect(f"{pg} user=postgres", autocommit=True) as admin,
        psycopg.connect(f"{pg} user=ingest", autocommit=True) as ingest,
        psycopg.connect(f"{pg} user=app", autocommit=True) as app,
    ):
        yield admin, ingest, app


def load(ingest: psycopg.Connection, docs: list[Document]) -> None:
    seed.load_documents(ingest, seed.INSURER, [(d, seed.roles_for(d, seed.INSURER)) for d in docs])


def visible(app: psycopg.Connection, token: str) -> set[str]:
    """Log in with the raw token, then read documents as that user."""
    who = app.execute("SELECT * FROM authenticate(%s)", (seed.token_hash(token),)).fetchone()
    if who is None:
        return set()
    with app.transaction():
        app.execute(
            "SELECT set_config('app.tenant_id', %s, true), set_config('app.user_id', %s, true)",
            (str(who[0]), str(who[1])),
        )
        return {row[0] for row in app.execute("SELECT source_id FROM documents")}


def test_each_role_sees_its_documents(db: tuple) -> None:
    admin, ingest, app = db
    tokens = seed.seed_identities(admin)
    load(ingest, DOCS)

    def seen(role: str) -> set[str]:
        return visible(app, tokens[f"{seed.INSURER}/{role}"])

    assert seen("claims_reviewer") == {"drug", "wheelchair", "uncategorised"}
    assert seen("equipment_coordinator") == {"wheelchair"}
    assert seen("pharmacy_reviewer") == {"drug"}
    bank = visible(app, tokens[f"{seed.BANK}/analyst"])
    assert bank.isdisjoint(d.source_id for d in DOCS)


def test_second_run_is_identical_and_old_tokens_stop(db: tuple) -> None:
    admin, ingest, app = db
    old = seed.seed_identities(admin)
    load(ingest, DOCS)
    snapshot = (
        "SELECT d.source_id, d.id, r.role_id FROM documents d JOIN document_roles r "
        "ON r.document_id = d.id ORDER BY 1, 3"
    )
    before = admin.execute(snapshot).fetchall()

    seed.seed_identities(admin)
    load(ingest, DOCS)
    assert admin.execute(snapshot).fetchall() == before
    assert visible(app, old[f"{seed.INSURER}/claims_reviewer"]) == set()


def test_removed_grant_disappears(db: tuple) -> None:
    admin, ingest, app = db
    tokens = seed.seed_identities(admin)
    load(ingest, DOCS)
    load(ingest, [replace(DOCS[0], categories=frozenset()), *DOCS[1:]])
    assert visible(app, tokens[f"{seed.INSURER}/pharmacy_reviewer"]) == set()


def test_bank_roles_see_only_their_items(db: tuple) -> None:
    admin, ingest, app = db
    tokens = seed.seed_identities(admin)
    docs = [_doc(f"item-{n}", f"Item {n}") for n in ("1", "1A", "7", "7A", "8")]
    seed.load_documents(ingest, seed.BANK, [(d, seed.roles_for(d, seed.BANK)) for d in docs])

    def seen(role: str) -> set[str]:
        return visible(app, tokens[f"{seed.BANK}/{role}"])

    assert seen("analyst") == {"item-1", "item-7", "item-7A", "item-8"}
    assert seen("risk_officer") == {"item-1", "item-1A", "item-7", "item-7A"}
    assert seen("customer_service") == {"item-1"}


def test_token_file_is_private(tmp_path) -> None:
    path = tmp_path / "tokens.json"
    seed.write_tokens({"a": "b"}, path)
    assert path.stat().st_mode & 0o777 == 0o600
