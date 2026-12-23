# ADR 001: Where tenant and document permissions are enforced

**Status:** accepted, 2026-12-22. Both layers built and tested, each with the other off (2026-12-23). Full-text and `EXPLAIN` checks still open.

## Decision
One retrieval module filters by tenant and document. Postgres row-level security (RLS) enforces both again underneath.

## Constraints
- 3 or more roles per tenant with different document access.
- One developer, no security reviewer. Users, roles and permissions are synthetic.

## Design
- Only the retrieval module queries chunks.
- The app role does not own the tables and has no `BYPASSRLS`. Tables use `FORCE ROW LEVEL SECURITY`. Migrations use a separate role.
- Tenant and user are set per transaction. Missing context raises an error, because zero rows would look like a correct "no evidence" refusal. The policy rejects both unset and empty values with a helper that raises, and a test covers a reused connection.
- Policies read current grants from the database, so revocation applies from the next transaction.
- Unique and foreign keys include `tenant_id`, because constraint checks bypass RLS.
- The ingestion worker has its own tenant-scoped role.

## Options rejected
| Option | Why rejected |
|---|---|
| A: app filters only | One bug leaks across tenants |
| B-lite: RLS for tenant only | One bug in the retrieval module leaks across roles |
| C: schema or database per tenant | More migrations and pools; still needs document rules inside each tenant |

## What production systems do
Based on vendors' own descriptions, some read only as search excerpts.
- Document permissions are mostly filtered by access list at query time, in the app or search layer: [Slack AI](https://slack.engineering/how-we-built-slack-ai-to-be-secure-and-private/), [Glean](https://docs.glean.com/security/security-principles), [Azure AI Search](https://learn.microsoft.com/en-us/azure/search/search-security-trimming-for-azure-search), [AWS Bedrock](https://aws.amazon.com/blogs/architecture/secure-multi-tenant-rag-with-amazon-bedrock-and-verified-permissions/).
- RLS is documented for tenant isolation with pgvector: [AWS](https://aws.amazon.com/blogs/database/self-managed-multi-tenant-vector-search-with-amazon-aurora-postgresql/).
- I found no company saying it uses RLS for document-level permissions. That part of this design is unconventional.
- The [Microsoft multitenant RAG guide](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/secure-multitenant-rag) says RLS features are not typically used in multitenant stores because the design has to be built around them. It recommends an API layer as gatekeeper. We do both.

## Limits
- RLS trusts the context the app sets. A wrong user ID, or SQL injection that resets it, gets through.
- RLS does not cover caches, traces, logs or eval datasets.
- Table owners and superusers skip policies by default ([Postgres docs](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)).

## Risks to measure
- Full-text `@@` may not be leakproof, which could leave its index unused under RLS. Unverified.
- With an HNSW index, a narrow role can get too few results when the scan limits (`hnsw.max_scan_tuples`, memory) are reached, and before pgvector 1.0 also when iterative scan is off ([pgvector FAQ](https://github.com/pgvector/pgvector#why-are-there-less-results-for-a-query-after-adding-an-hnsw-index)). Pin the version and check its defaults.

## Switch when (proposed thresholds)
- Per-role recall@10 below 0.9 of exact search, or retrieval p95 above 500 ms, and document-level RLS is the measured cause: keep RLS for tenants only.
- A tenant requires physical separation: option C.

## At 10x
Guess: recall and latency for narrow roles break first.

## Phase 1 tests
- Each layer blocks cross-tenant and cross-role access with the other turned off.
- A pooled connection that already served a request with context, reused without context, raises an error.
- A revoked grant is gone on the next request.
- `EXPLAIN ANALYZE` as the app role; check `pg_proc.proleakproof` for the full-text and vector operators.

## Interview answer
"The products I looked at describe filtering by access list at query time. I do that in one retrieval module and add RLS, so a missing or wrong filter alone can't leak data. Both layers still trust the user context, so that has to come from the authenticated session."
