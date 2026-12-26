# Permission-aware RAG

Ask a question over private documents and get an answer that:

- uses only documents **your role** can read,
- cites the passage behind it, and
- refuses when there is no evidence.

The same question gets different results for different people. Asking *"When is a wheelchair covered?"* as three users of the demo insurer (live API run, 2026-12-23):

| User's role | Result |
|---|---|
| Claims reviewer (reads everything) | Answer with citations |
| Equipment coordinator (equipment and prosthetics) | Answer with citations |
| Pharmacy reviewer (drugs only) | Refused |

**Work in progress.** The command line and a local API work. With Langfuse keys set, each API request is traced (IDs, counts, tokens and cost; no question or document text). It runs on a local Kubernetes cluster (`kind`). Quality scores are not built yet.

**The documents are real and public. The tenants, users, roles and permissions are synthetic.** There are no customers, and no affiliation with any organisation named here.

## How a question is handled

```mermaid
flowchart LR
    Q[Question + token] --> A[Look up user from token]
    A --> E[Embed question<br/>Voyage]
    E --> R[Search only passages<br/>the user may read<br/>Postgres + pgvector]
    R --> M[Claude Haiku answers<br/>from the top 10]
    M --> C{Valid citation?}
    C -->|yes| Y[Answer]
    C -->|no| N[Refusal]
```

- **Permissions are enforced twice:** by the search query and by Postgres row-level security. Tests check each with the other switched off ([search](tests/test_retrieve.py), [database](tests/test_rls.py)).
- **The model never decides access.** It only sees passages the user is already allowed to read.
- **Citations are checked in code.** One that doesn't point to a retrieved passage is dropped.
- **A refusal reads the same** whether the evidence is missing or off limits.
- **An outage is an error, not a refusal.** The API returns 503.

## Demo tenants

| Tenant | Documents | Role | Can read |
|---|---|---|---|
| `demo-insurer` | CMS National Coverage Determinations | `claims_reviewer` | Everything |
| | | `equipment_coordinator` | Durable medical equipment, prosthetics |
| | | `pharmacy_reviewer` | Drugs and biologicals |
| `demo-bank` | FY2025 10-K sections from Western Alliance, East West Bancorp, Cullen/Frost | `analyst` | Items 1, 7, 7A, 8 |
| | | `risk_officer` | Items 1, 1A, 7, 7A |
| | | `customer_service` | Item 1 |

## Run it

You need Docker, [uv](https://docs.astral.sh/uv/), a Voyage API key and an Anthropic API key. Create `.env`:

```
VOYAGE_API_KEY=
ANTHROPIC_API_KEY=
SEC_USER_AGENT=   # your name and email; the SEC requires it for downloads
LANGFUSE_PUBLIC_KEY=   # optional: without the Langfuse keys, tracing is off
LANGFUSE_SECRET_KEY=
LANGFUSE_BASE_URL=     # the address of your Langfuse region
```

Load the data once:

```sh
infra/dev-db.sh                                   # local Postgres on 127.0.0.1:5434
uv run python -m rag.seed                         # synthetic users; tokens go to data/tokens.json
uv run --env-file .env python -m rag.sources.sec  # download the 10-K filings
uv run --env-file .env python -m rag.ingest       # download CMS data, split, embed, store
```

Start the API:

```sh
uv run --env-file .env uvicorn rag.api:app
```

Ask it something, from a second terminal:

```sh
TOKEN=$(python3 -c 'import json; print(json.load(open("data/tokens.json"))["demo-insurer/claims_reviewer"])')
curl -s http://127.0.0.1:8000/ask \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question": "When is a wheelchair covered?"}' | python3 -m json.tool
```

Swap the role name to see what another user gets. Without a payment card on the Voyage account, loading is slow and only three questions a minute get through.

Tests need Docker and no API keys:

```sh
uv run pytest
uv run ruff check .
```

## Run it on Kubernetes (kind)

Needs Docker, `kind`, `kubectl`, and the development database loaded as above: it is the source of the first copy of the data, so a new cluster does not spend an hour embedding.

```sh
deploy/up.sh                                                # cluster, image, database, data
uv run --env-file .env python deploy/kube_secrets.py keys   # your API keys, as Kubernetes Secrets
deploy/up.sh                                                # loading job, then the API
kubectl --context kind-rag port-forward service/api 8000    # then ask with curl, as above
```

Remove it with `kind delete cluster --name rag`.

## Known limits

- **The data can be out of date.** CMS's download can lag its website. The export downloaded 2026-12-26 still holds only the replaced version of the TAVR policy (NCD 20.32), and no longer its end date. The end date is restored by a correction in the code, so the answer says that version ended. A stale policy with no end date cannot be detected.
- **Cited does not mean checked.** A citation shows which passage was used, not that every sentence is supported by it. Unsupported sentences have been seen in live runs ([observed failures](evals/observed-failures.md)).
- **No measured quality yet.** A 30-question evaluation set is planned for this phase.
- **Public and synthetic data only.** Questions and passages are sent to Voyage and Anthropic.
- **Demo login only.** One token per synthetic user, with no expiry and no rate limit.

## Design decisions

Each records the options that were rejected.

- [Permission enforcement](docs/adr/001-permission-enforcement.md)
- [Retrieval index](docs/adr/002-retrieval-index.md)
- [Embedding model](docs/adr/003-embedding-model.md)
- [Tracing](docs/adr/004-tracing.md)
- [Ingestion](docs/adr/005-ingestion.md)
- [Cluster data](docs/adr/006-cluster-data.md)
- [Cluster database logins](docs/adr/007-cluster-database-logins.md)
- [Health checks](docs/adr/008-health-checks.md)

[Phase 1 plan](docs/plans/phase-1.md)
