# Phase 1 plan: thin slice

## Context
ADRs 001-003 are written; there is no code yet. Phase 1 builds the smallest end-to-end path: ingest, retrieve, cite, keep tenants and roles apart, trace, and measure on 30 questions.
**Exit test:** it works end to end on local Kubernetes (`kind`).

**Time:** 13 steps of up to 2 hours, about 25 hours of your time (estimate). That is about 2 weeks and a quarter of the 80-120 hour budget. Log actual hours per step, then re-estimate the project.

## What you're approving
| Item | Choice | Rejected |
|---|---|---|
| Ingestion | One re-runnable Kubernetes Job (changes CLAUDE.md default) | Queue + worker: add when uploads or retries need it |
| Tracing | Langfuse Cloud free plan | Self-host: its stated minimums total about 21 GiB; you have 18 GB, Docker has 8 |
| Answer model | `claude-haiku-5-5`, effort low, explicit `max_tokens` | Sonnet: only if evals fail ($2/$10 vs $0.10/$0.50 per million tokens) |
| Embeddings | `voyage-4`, 1,024 dims (ADR 003), called with `httpx` | - |
| Database | `pgvector/pgvector:0.8.7-pg18`, plain SQL migrations | pgvector 1.0.0: two weeks old, exact search needs nothing from it. Alembic |
| Deploy | Plain manifests, `kubectl apply -k` | Helm: later |
| Install | `kind` | - |
| Python packages | fastapi, uvicorn, psycopg (binary, pool), pgvector, anthropic, httpx, langfuse, beautifulsoup4; dev: pytest, ruff | - |
| Git | `git init`, small local commits, no push | - |

## Design
**Data.**
- Insurer: CMS National Coverage Determinations only (about 2 MB CSV). Corrected in step 4: a few policies do mention CPT codes. All are flagged `NCD_AMA` = False and the Read Me states no licence terms; CMS text stays out of the repo.
- Bank: 2-3 public 10-K filings. Each Item is its own document, so roles can differ.
- 3 synthetic roles per tenant, one deliberately narrow. Users, roles and permissions are labelled synthetic.

**Schema.** `tenants, users, roles, user_roles, api_tokens, documents (version), document_roles, chunks (text, embedding vector(1024), embed_model, embed_dim)`. Tenant tables, including grant tables, have `tenant_id`, tenant-scoped keys and forced RLS.

**Roles in Postgres.** Migration role; `app` (read, tenant + document policy); `ingest` (write, tenant policy). A helper function raises when context is unset or empty. Login is a token per synthetic user, looked up by one narrow `SECURITY DEFINER` function before any context exists. No user ID headers.

**Ingest.** Parse, split by paragraph into chunks of about 350 words with overlap, embed (`input_type=document`, `truncation=False`). Re-running is safe; a new version removes the old chunks in one transaction.

**Answer.** `POST /ask`: authenticate, set context, embed question, exact search filtered by tenant and role, top 10, send as `search_result` blocks with citations on.
- Each citation's `search_result_index` maps to a chunk retrieved in this request.
- No chunks or no valid citations means refusal. Same wording for "no evidence" and "no access".
- Prompt treats passages as data, never instructions. No JSON-only output (it can lose citations).
- Decided in step 8: if the passages answer only part of a question, answer that part with citations and say what is missing. The model replies `NOT_FOUND` when they answer none of it.
- CMS's termination date means that version ended, not that the policy was withdrawn. Passages are labelled `VERSION ENDED`, the column is `version_ended_on`, and insurer answers show when the CMS export was downloaded, and that it may lag the website.

**Traces.** One per request: auth, retrieval, model, prompt version, tokens, cost, chunk IDs, refusal reason. No passage or question text leaves the machine through traces. Free-plan limits: check at step 10.

## Steps
| # | Work | Files | Done when |
|---|---|---|---|
| 1 | Save this plan, ADR 004 (tracing), ADR 005 (ingestion), repo skeleton | `docs/`, `pyproject.toml`, `.gitignore`, `.env.example` | ruff and pytest run |
| 2 | Schema, database roles, RLS | `infra/sql/001_init.sql` | applies to a fresh container |
| 3 | RLS tests | `tests/test_rls.py` | tests below pass |
| 4 | NCD download and parse; synthetic seed | `src/rag/sources/cms.py`, `src/rag/seed.py` | documents and grants loaded |
| 5 | 10-K download and split by Item | `src/rag/sources/sec.py`, one test | Items look right by eye |
| 6 | Chunk, embed, ingest, replace versions | `src/rag/ingest.py` | counts per tenant printed |
| 7 | Retrieval module | `src/rag/retrieve.py` | tests with RLS off pass |
| 8 | Answer, citations, refusal | `src/rag/answer.py` | tests pass |
| 9 | API and token auth | `src/rag/api.py` | two users get different sources |
| 10 | Tracing | `src/rag/tracing.py` | trace visible in Langfuse |
| 11 | Deploy to `kind` | `Dockerfile`, `deploy/` | exit test steps pass |
| 12 | 30 questions; you verify every label | `evals/questions.jsonl` | you sign off |
| 13 | Eval runner, p95, `EXPLAIN`, report | `evals/run.py`, `evals/reports/` | report saved |

## Your actions
- Create Anthropic, Voyage and Langfuse keys; put them in `.env`.
- Set `SEC_USER_AGENT` in `.env` with the contact you want SEC to see (needed from step 5).
- **Gate before step 6:** we read Voyage's data retention and training terms and its limits without a payment card. You decide whether to continue.

## Tests and verification (real Postgres, no mocks)
- Module filter off: raw `SELECT` on chunks as `app` returns only allowed rows.
- RLS off: retrieval module run as a test-only BYPASSRLS role returns only allowed rows.
- Reused pooled connection without context raises.
- Revoked grant is gone on the next request.
- Re-ingested document: old chunks no longer returned.
- `EXPLAIN (ANALYZE, BUFFERS)` as `app`; `proleakproof` query for text-search and vector operators.
- p95: about 200 repeated retrievals with cached question embeddings.
- Before any step is called done: `uv run ruff check .` and `uv run pytest`, output shown.

## Evals
30 questions across both tenants, including unanswerable, ambiguous, outdated, cross-role and cross-tenant. Labels are a document plus a quoted snippet, so they survive new chunking. Run 3 times and report the spread.
Measures: recall@10, MRR, correct refusals, false refusals, valid citations, citation accuracy (checked by hand), leaks. **Only hard pass mark: zero leaks.** The rest is the baseline; groundedness judging is phase 2.

**Exit test:** fresh `kind` cluster; two roles ask the same question and see different sources; a cross-tenant question is refused; the trace appears in Langfuse; the eval report is saved.

## Non-goals
Hybrid search, reranking, vector index, LLM judge, CI gate, PII and injection guards, UI, Helm, LCDs.

## Risks
- 10-K HTML parsing is the biggest schedule risk. Fallback: 2 filings, or cut to selected Items.
- Haiku 5.5 thinks adaptively and takes no `temperature`, so answers vary between runs.
- Questions and retrieved passages go to Voyage and Anthropic (public documents, synthetic users).

## Cost
About $0.05 per 30-question run: step 8's live runs used 7.7K-10.9K tokens in, $0.0009-$0.0019 per answer. Voyage and Langfuse on free allowances. Well under the $15 monthly cap.