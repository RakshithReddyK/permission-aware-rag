# ADR 002: Vector search method and table layout

**Status:** accepted, 2026-12-22. Exact search built (2026-12-23). p95 and `EXPLAIN` not yet measured.

## Decision
Exact search over one chunks table, with a B-tree index on `tenant_id`. No vector index.

## Constraints
- ADR 001: every query is filtered by tenant and role.
- 2 curated tenants on a laptop; about 50 generated tenants in phase 7.
- Corpus: 658 insurer passages and 867 bank passages.

## Why
- Filtering cannot make it miss a nearest match, for any role.
- It is the baseline any later index is measured against.
- Index error stays out of the phase 3 ablation.

## Options rejected
| Option | Why rejected |
|---|---|
| One shared HNSW index | Can lose results: tenants affect each other, and narrow roles can get too few |
| Partition by tenant, HNSW on each | Setup not yet justified. It fixes interference between tenants, not narrow roles within one. Planned next step |

## Against this choice
- pgvector says exact search suits [filters that match a small share of rows](https://github.com/pgvector/pgvector#filtering). With two tenants each may match about half, so the choice rests on the corpus being small (a guess).
- pgvector recommends [partitioning or separate tables](https://github.com/pgvector/pgvector#multitenancy) for tenant isolation.
- HNSW is the usual starting point in practice ([AWS Aurora guide](https://aws.amazon.com/blogs/database/self-managed-multi-tenant-vector-search-with-amazon-aurora-postgresql/)).

## Switch when (proposed threshold)
Retrieval p95 above 500 ms as the app role, on the largest tenant with its broadest role, and `EXPLAIN` shows vector search is the cause. Then move to partitioned HNSW and measure recall per role. This needs a new partitioned table and a copy or re-ingest (likely; not checked). ADR 001's tenant-scoped keys help.

## Two meanings of recall
- **Against exact search:** what an index loses. It is 1.0 by definition here, so only ADR 001's p95 trigger applies for now.
- **Recall@10 against labeled questions:** whether retrieval finds the right chunk. It can still be poor.

## At 10x
Likely: the largest tenant's chunk count combined with concurrent queries breaks first.

## Phase 1 checks
- Count chunks per tenant.
- p95 and `EXPLAIN (ANALYZE, BUFFERS)` as the app role.
- Pin the pgvector version (1.0.0 was released 2026-12-08).

## Interview answer
"I started with exact search because my corpus was small and permission filtering couldn't cause missed matches. I'd move to HNSW partitioned by tenant when p95 passed my limit, and check recall for each role."
