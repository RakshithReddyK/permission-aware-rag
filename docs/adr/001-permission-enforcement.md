# ADR 001: Where tenant and document permissions are enforced

I check permissions twice. One retrieval module filters by tenant and document, and Postgres row-level security (RLS) applies the same rules again underneath. If I get the query wrong, the database still holds the line.

I settled on this on 2026-12-22. Both layers are built, and by 2026-12-23 each had been tested with the other switched off. I still have to check `EXPLAIN` output, and full-text search once I add it.

The setup I was designing for: each tenant has at least three roles that see different documents, and I'm working alone with nobody reviewing the security. The users, roles and permissions are all synthetic.

## How it works

- Only the retrieval module queries passages.
- The app's database role doesn't own the tables and can't bypass RLS. Every table uses `FORCE ROW LEVEL SECURITY`, and schema changes run under a different role.
- Tenant and user are set per transaction. If they're missing, the query raises an error. Returning zero rows would be worse, because it looks exactly like an honest "I found nothing". The check rejects empty values as well as unset ones, and a test covers a reused connection.
- Policies read the current grants, so taking access away applies from the next transaction.
- Unique and foreign keys include `tenant_id`, because constraint checks ignore RLS.
- The loading job has its own role, limited to one tenant at a time.

## What else I considered

| Option | Why not |
|---|---|
| Filter in the app only | One bug leaks data across tenants |
| RLS for tenants only | One bug in the retrieval module leaks across roles |
| A schema or database per tenant | More migrations and connection pools, and I'd still need document rules inside each tenant |

## How others do it

This comes from vendors' own descriptions, some of which I only read as search excerpts.

- Most filter document permissions by access list at query time, in the app or the search layer: [Slack AI](https://slack.engineering/how-we-built-slack-ai-to-be-secure-and-private/), [Glean](https://docs.glean.com/security/security-principles), [Azure AI Search](https://learn.microsoft.com/en-us/azure/search/search-security-trimming-for-azure-search), [AWS Bedrock](https://aws.amazon.com/blogs/architecture/secure-multi-tenant-rag-with-amazon-bedrock-and-verified-permissions/).
- AWS documents RLS for [tenant isolation with pgvector](https://aws.amazon.com/blogs/database/self-managed-multi-tenant-vector-search-with-amazon-aurora-postgresql/).
- I didn't find any company saying it uses RLS for document-level permissions, so that part of my design is unusual.
- [Microsoft's multitenant RAG guide](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/secure-multitenant-rag) says RLS isn't typically used in multitenant stores, because you have to design around it, and recommends an API layer as the gatekeeper. I do both.

## What this doesn't protect against

- RLS believes whatever the app tells it. A wrong user ID, or SQL injection that resets it, gets through.
- It does nothing for caches, traces, logs or evaluation data.
- Table owners and superusers skip policies by default ([Postgres docs](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)).

## Things I still need to measure

- Full-text `@@` may not be leakproof, which could stop its index being used under RLS. I haven't verified this.
- With an HNSW index, a role that sees very little can get too few results once the scan limits are hit ([pgvector FAQ](https://github.com/pgvector/pgvector#why-are-there-less-results-for-a-query-after-adding-an-hnsw-index)). I'd pin the version and check its defaults first.

## When I'd change it

These thresholds are proposals. If document-level RLS turns out to be the cause of per-role recall@10 falling below 0.9 of exact search, or retrieval p95 going over 500 ms, I'd keep RLS for tenants only. If a tenant needed physical separation, I'd give it its own schema or database.

At ten times the size, I expect recall and speed for the narrowest roles to suffer first. That's a guess.
