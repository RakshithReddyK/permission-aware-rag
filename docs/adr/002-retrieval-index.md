# ADR 002: Vector search method and table layout

I use exact search over a single passages table, with an ordinary index on `tenant_id` and no vector index.

I chose this on 2026-12-22 and built it on 2026-12-23. I haven't measured p95 or looked at `EXPLAIN` yet.

Every query is filtered by tenant and role (ADR 001). Today that means two tenants on a laptop, with 658 insurer passages and 867 bank passages. Phase 7 adds about 50 generated tenants.

## Why

- Filtering can't make exact search miss a nearest match, whatever the role.
- It gives me a baseline to judge any later index against.
- It keeps index error out of the phase 3 experiments, where I want to see what each retrieval change adds.

## What else I considered

| Option | Why not |
|---|---|
| One shared HNSW index | It can lose results: tenants affect each other, and narrow roles can get too few |
| Partition by tenant, with HNSW on each | Not worth the setup yet. It stops tenants interfering with each other but doesn't help a narrow role inside one. This is my likely next step |

## The case against my choice

- pgvector says exact search suits [filters that match a small share of rows](https://github.com/pgvector/pgvector#filtering). With two tenants, each filter may match about half, so I'm relying on the data being small. That's a guess.
- pgvector recommends [partitioning or separate tables](https://github.com/pgvector/pgvector#multitenancy) to isolate tenants.
- HNSW is where most people start ([AWS Aurora guide](https://aws.amazon.com/blogs/database/self-managed-multi-tenant-vector-search-with-amazon-aurora-postgresql/)).

## When I'd change it

If retrieval p95 goes over 500 ms for the broadest role on the largest tenant, and `EXPLAIN` shows vector search is the reason, I'd move to HNSW partitioned by tenant and measure recall for each role. I expect that to need a new table and a copy or reload of the data, though I haven't checked. The tenant-scoped keys from ADR 001 should help.

The number I expect to break first at scale is latency: the largest tenant's passage count combined with many queries at once.

## Two different kinds of recall

- **Against exact search:** what an index loses. Today it's 1.0 by definition, so only the latency trigger applies.
- **Recall@10 on labelled questions:** whether search finds the right passage at all. This can still be poor, and it's what the evaluations will measure.

## Still to check

- Passage counts per tenant.
- p95 and `EXPLAIN (ANALYZE, BUFFERS)` as the app role.
- The pgvector version stays pinned (1.0.0 came out on 2026-12-08).
