"""Load SYNTHETIC tenants, users, roles and permissions, then the public documents.

No real company, person or permission is represented here.

    DATABASE_ADMIN_URL=... DATABASE_INGEST_URL=... uv run python -m rag.seed
"""

import hashlib
import json
import os
import secrets
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg

from rag.sources import Document, cms, sec

# Synthetic access rules: role -> document categories it may read, None meaning every
# document. Categories are CMS benefit categories (insurer) or 10-K Items (bank).
INSURER, BANK = "demo-insurer", "demo-bank"
INSURER_ROLES: dict[str, frozenset[str] | None] = {
    "claims_reviewer": None,
    "equipment_coordinator": frozenset({"Durable Medical Equipment", "Prosthetic Devices"}),
    "pharmacy_reviewer": frozenset({"Drugs and Biologicals"}),
}
BANK_ROLES: dict[str, frozenset[str] | None] = {
    "analyst": frozenset({"Item 1", "Item 7", "Item 7A", "Item 8"}),
    "risk_officer": frozenset({"Item 1", "Item 1A", "Item 7", "Item 7A"}),
    "customer_service": frozenset({"Item 1"}),
}
TENANT_ROLES = {INSURER: INSURER_ROLES, BANK: BANK_ROLES}


def stable_id(*parts: str) -> UUID:
    """Fixed IDs: the ingest role cannot look a tenant up by name before knowing its ID."""
    return uuid5(NAMESPACE_URL, "rag-demo/" + "/".join(parts))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def roles_for(document: Document, tenant: str) -> list[str]:
    return [
        role
        for role, allowed in TENANT_ROLES[tenant].items()
        if allowed is None or document.categories & allowed
    ]


def seed_identities(admin: psycopg.Connection) -> dict[str, str]:
    """One user per role. Returns new raw tokens ("tenant/user"); older ones stop working."""
    tokens = {}
    with admin.transaction():
        for tenant, roles in TENANT_ROLES.items():
            tenant_id = stable_id(tenant)
            admin.execute(
                "INSERT INTO tenants (id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (tenant_id, tenant),
            )
            admin.execute("DELETE FROM user_roles WHERE tenant_id = %s", (tenant_id,))
            admin.execute("DELETE FROM api_tokens WHERE tenant_id = %s", (tenant_id,))
            for role in roles:
                role_id, user_id = stable_id(tenant, "role", role), stable_id(tenant, "user", role)
                for table, row_id in (("roles", role_id), ("users", user_id)):
                    admin.execute(
                        f"INSERT INTO {table} (tenant_id, id, name) VALUES (%s, %s, %s) "
                        "ON CONFLICT DO NOTHING",
                        (tenant_id, row_id, role),
                    )
                admin.execute(
                    "INSERT INTO user_roles VALUES (%s, %s, %s)", (tenant_id, user_id, role_id)
                )
                token = secrets.token_urlsafe(32)
                admin.execute(
                    "INSERT INTO api_tokens VALUES (%s, %s, %s)",
                    (token_hash(token), tenant_id, user_id),
                )
                tokens[f"{tenant}/{role}"] = token
    return tokens


def load_documents(
    ingest: psycopg.Connection, tenant: str, documents: Iterable[tuple[Document, list[str]]]
) -> None:
    """Upsert documents and replace their grants, all in one transaction."""
    tenant_id = stable_id(tenant)
    with ingest.transaction():
        ingest.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        for doc, roles in documents:
            (document_id,) = ingest.execute(
                "INSERT INTO documents (tenant_id, source_id, version, title, source_url, "
                "effective_on, retired_on) VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, source_id) DO UPDATE SET "
                "version = excluded.version, title = excluded.title, "
                "source_url = excluded.source_url, effective_on = excluded.effective_on, "
                "retired_on = excluded.retired_on RETURNING id",
                (tenant_id, doc.source_id, doc.version, doc.title, doc.source_url,
                 doc.effective_on, doc.retired_on),
            ).fetchone()
            ingest.execute(
                "DELETE FROM document_roles WHERE tenant_id = %s AND document_id = %s",
                (tenant_id, document_id),
            )
            for role in roles:
                ingest.execute(
                    "INSERT INTO document_roles VALUES (%s, %s, %s)",
                    (tenant_id, document_id, stable_id(tenant, "role", role)),
                )


def write_tokens(tokens: dict[str, str], path: Path = Path("data/tokens.json")) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600)
    path.chmod(0o600)
    path.write_text(json.dumps(tokens, indent=2))


def main() -> None:
    # Parse everything first, so a bad file stops the run before any token changes.
    if missing := [t for t in sec.FILERS if not (sec.DIRECTORY / f"{t}.htm").exists()]:
        raise SystemExit(f"Missing filings {missing}: run python -m rag.sources.sec first")
    documents = {
        INSURER: cms.parse(cms.download()),
        BANK: [document for ticker in sec.FILERS for document in sec.parse(ticker)],
    }
    with psycopg.connect(os.environ["DATABASE_ADMIN_URL"], autocommit=True) as admin:
        write_tokens(seed_identities(admin))
    with psycopg.connect(os.environ["DATABASE_INGEST_URL"], autocommit=True) as ingest:
        for tenant, docs in documents.items():
            load_documents(ingest, tenant, ((d, roles_for(d, tenant)) for d in docs))

    for tenant, docs in documents.items():
        retired = sum(1 for d in docs if d.retired_on and d.retired_on <= date.today())
        print(f"{tenant}: {len(docs)} documents, {retired} retired")
        for role in TENANT_ROLES[tenant]:
            print(f"  {role}: {sum(role in roles_for(d, tenant) for d in docs)}")
    print("Tokens written to data/tokens.json")


if __name__ == "__main__":
    main()
