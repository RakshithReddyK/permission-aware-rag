"""The database layer alone (ADR 001): raw SQL, no application filter.

All tenants, users and permissions here are synthetic. Every table is loaded on purpose:
on a table with no rows to scan, Postgres may never evaluate the context check.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import psycopg
import pytest
from psycopg import errors
from psycopg_pool import ConnectionPool

A, B = UUID(int=0xA), UUID(int=0xB)
BROAD, NARROW, OTHER = UUID(int=0xA1), UUID(int=0xA2), UUID(int=0xB1)  # users
ROLE_BROAD, ROLE_NARROW, ROLE_B = UUID(int=0xAB), UUID(int=0xAC), UUID(int=0xBB)
DOC_OPEN, DOC_SECRET, DOC_B = UUID(int=0xD1), UUID(int=0xD2), UUID(int=0xD3)
VECTOR = str([0.1] * 1024)
TENANT_TABLES = ["users", "roles", "user_roles", "documents", "document_roles", "chunks"]


@pytest.fixture(scope="module")
def admin(pg: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(f"{pg} user=postgres", autocommit=True) as conn:
        cur = conn.cursor()
        cur.executemany("INSERT INTO tenants VALUES (%s, %s)", [(A, "A"), (B, "B")])
        cur.executemany(
            "INSERT INTO users (tenant_id, id, name) VALUES (%s, %s, %s)",
            [(A, BROAD, "broad"), (A, NARROW, "narrow"), (B, OTHER, "other")],
        )
        cur.executemany(
            "INSERT INTO roles (tenant_id, id, name) VALUES (%s, %s, %s)",
            [(A, ROLE_BROAD, "broad"), (A, ROLE_NARROW, "narrow"), (B, ROLE_B, "broad")],
        )
        cur.executemany(
            "INSERT INTO user_roles VALUES (%s, %s, %s)",
            [(A, BROAD, ROLE_BROAD), (A, NARROW, ROLE_NARROW), (B, OTHER, ROLE_B)],
        )
        cur.execute("INSERT INTO api_tokens VALUES ('hash-narrow', %s, %s)", (A, NARROW))
        cur.executemany(
            "INSERT INTO documents (tenant_id, id, source_id, title) VALUES (%s, %s, %s, %s)",
            [(A, DOC_OPEN, "open", "a-open"), (A, DOC_SECRET, "secret", "a-secret"),
             (B, DOC_B, "open", "b-open")],
        )
        cur.executemany(
            "INSERT INTO document_roles VALUES (%s, %s, %s)",
            [(A, DOC_OPEN, ROLE_BROAD), (A, DOC_OPEN, ROLE_NARROW),
             (A, DOC_SECRET, ROLE_BROAD), (B, DOC_B, ROLE_B)],
        )
        cur.execute(
            "INSERT INTO chunks (tenant_id, document_id, ordinal, text, embedding, "
            "embed_model, embed_dim) "
            "SELECT tenant_id, id, 0, title, %s::vector, 'test', 1024 FROM documents "
            "WHERE tenant_id IN (%s, %s)",
            (VECTOR, A, B),
        )
        yield conn


@pytest.fixture
def app(pg: str, admin: psycopg.Connection) -> Iterator[psycopg.Connection]:
    with psycopg.connect(f"{pg} user=app", autocommit=True) as conn:
        yield conn


@pytest.fixture
def ingest(pg: str, admin: psycopg.Connection) -> Iterator[psycopg.Connection]:
    with psycopg.connect(f"{pg} user=ingest", autocommit=True) as conn:
        yield conn


@contextmanager
def context(
    conn: psycopg.Connection, tenant: UUID | None = None, user: UUID | None = None
) -> Iterator[psycopg.Connection]:
    with conn.transaction():
        for name, value in (("app.tenant_id", tenant), ("app.user_id", user)):
            if value:
                conn.execute("SELECT set_config(%s, %s, true)", (name, str(value)))
        yield conn


def texts(conn: psycopg.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT text FROM chunks")}


@pytest.mark.parametrize(
    ("tenant", "user", "expected"),
    [
        (A, BROAD, {"a-open", "a-secret"}),
        (A, NARROW, {"a-open"}),
        (B, OTHER, {"b-open"}),
        (A, OTHER, set()),  # a user from another tenant gets nothing
    ],
)
def test_chunks_follow_tenant_and_role(
    app: psycopg.Connection, tenant: UUID, user: UUID, expected: set[str]
) -> None:
    with context(app, tenant, user):
        assert texts(app) == expected


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_no_table_shows_another_tenant(app: psycopg.Connection, table: str) -> None:
    with context(app, A, BROAD):
        seen = {row[0] for row in app.execute(f"SELECT tenant_id FROM {table}")}
    assert seen == {A}


def test_documents_follow_role(app: psycopg.Connection) -> None:
    with context(app, A, NARROW):
        assert app.execute("SELECT title FROM documents").fetchall() == [("a-open",)]


@pytest.mark.parametrize(("tenant", "user"), [(None, None), (A, None), (None, BROAD)])
def test_missing_context_raises(
    app: psycopg.Connection, tenant: UUID | None, user: UUID | None
) -> None:
    with (
        pytest.raises(errors.RaiseException, match="missing request context"),
        context(app, tenant, user),
    ):
        texts(app)


def test_reused_pooled_connection_does_not_keep_context(
    pg: str, admin: psycopg.Connection
) -> None:
    with ConnectionPool(
        f"{pg} user=app", min_size=1, max_size=1, kwargs={"autocommit": True}
    ) as pool:
        with pool.connection() as conn, context(conn, A, BROAD):
            first = conn.info.backend_pid
            assert texts(conn)
        with pool.connection() as conn:
            assert conn.info.backend_pid == first  # really the same connection
            left = conn.execute("SELECT current_setting('app.tenant_id', true)").fetchone()
            assert left == ("",)  # empty, not unset: the case the helper must reject
            with pytest.raises(errors.RaiseException, match="missing request context"):
                texts(conn)


def test_revoked_role_is_gone_on_next_transaction(
    app: psycopg.Connection, admin: psycopg.Connection
) -> None:
    with context(app, A, NARROW):
        assert texts(app) == {"a-open"}
    admin.execute("DELETE FROM user_roles WHERE user_id = %s", (NARROW,))
    try:
        with context(app, A, NARROW):
            assert texts(app) == set()
    finally:
        admin.execute("INSERT INTO user_roles VALUES (%s, %s, %s)", (A, NARROW, ROLE_NARROW))


def test_login_works_without_reading_tokens(app: psycopg.Connection) -> None:
    lookup = "SELECT * FROM authenticate(%s)"
    assert app.execute(lookup, ("hash-narrow",)).fetchall() == [(A, NARROW)]
    assert app.execute(lookup, ("wrong",)).fetchall() == []
    with pytest.raises(errors.InsufficientPrivilege):
        app.execute("SELECT * FROM api_tokens")


@pytest.mark.parametrize(
    "statement",
    ["DELETE FROM chunks", "UPDATE documents SET title = 'x'", "CREATE TABLE x (i int)"],
)
def test_app_cannot_write(app: psycopg.Connection, statement: str) -> None:
    with (
        pytest.raises(errors.InsufficientPrivilege),
        context(app, A, BROAD),
    ):
        app.execute(statement)


def test_ingest_cannot_touch_another_tenant(
    ingest: psycopg.Connection, admin: psycopg.Connection
) -> None:
    with context(ingest, A):
        assert texts(ingest) == {"a-open", "a-secret"}
        changed = ingest.execute("UPDATE documents SET title = 'x' WHERE tenant_id = %s", (B,))
        deleted = ingest.execute("DELETE FROM chunks WHERE tenant_id = %s", (B,))
        assert (changed.rowcount, deleted.rowcount) == (0, 0)
    with (
        pytest.raises(errors.InsufficientPrivilege, match="row-level security"),
        context(ingest, A),
    ):
        ingest.execute(
            "INSERT INTO documents (tenant_id, source_id, title) VALUES (%s, 'e', 'e')", (B,)
        )


def test_chunk_cannot_point_at_another_tenants_document(ingest: psycopg.Connection) -> None:
    with (
        pytest.raises(errors.ForeignKeyViolation),
        context(ingest, A),
    ):
        ingest.execute(
            "INSERT INTO chunks (tenant_id, document_id, ordinal, text, embedding, "
            "embed_model, embed_dim) VALUES (%s, %s, 1, 'x', %s::vector, 'test', 1024)",
            (A, DOC_B, VECTOR),
        )


def test_every_table_forces_rls_and_no_runtime_role_bypasses_it(
    admin: psycopg.Connection,
) -> None:
    # Covers tables added later: a new one without forced RLS fails here.
    unprotected = admin.execute(
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
        "AND relkind IN ('r', 'p') AND NOT (relrowsecurity AND relforcerowsecurity)"
    ).fetchall()
    assert unprotected == []
    powerful = admin.execute(
        "SELECT rolname FROM pg_roles WHERE rolname IN ('app', 'ingest', 'auth_reader') "
        "AND (rolsuper OR rolbypassrls)"
    ).fetchall()
    assert powerful == []
