# ADR 003: Embedding model

**Status:** accepted, 2026-12-22. Not yet built or tested.

## Decision
Voyage hosted API, `voyage-4`, 1,024 dimensions. This is a starting choice, to be confirmed by evals in phase 3.

## Why
- Behaves the same on the laptop and on AWS, with no model server to run.
- Cost is negligible: [200 million free tokens](https://docs.voyageai.com/docs/pricing), then $0.06 per million. An illustrative 50 million tokens (100,000 passages of 500, not a count) is about $3.
- [4-series models share one embedding space](https://docs.voyageai.com/docs/embeddings) (vendor claim), so the query model can change without re-embedding.
- 1,024 dimensions stays under the 2,000 limit for an HNSW index on `vector`, which ADR 002 may add later.

## Options rejected
| Option | Why rejected |
|---|---|
| `voyage-4-nano`, run locally | Smaller model; a model server to run in every environment |
| Ollama `qwen3-embedding:0.6b` | Free and self-run, but in AWS it needs its own server, likely without a GPU. Defensible alternative |
| Ollama `embeddinggemma-2:270m` | Same trade-off; 768 dimensions, 8K input |
| OpenAI `text-embedding-3-small` | No tested advantage |
| `voyage-finance-2` | Suits only the bank tenant; two models add complexity |

No quality comparison on our documents exists for any of these.

## Against this choice
- Passages and questions go to a third party. Acceptable for public filings and synthetic users. If data cannot leave, self-host embeddings, and note that answer generation by Claude also sends text out.
- A Voyage outage stops vector search.

## Rules
- Store model name and dimension with each chunk.
- Set `input_type` to `document` or `query`.
- Set `truncation=False`, so over-long text raises an error instead of being cut.
- API key in `.env`; never logged or traced.

## Data terms (checked 2026-12-22, https://docs.voyageai.com/docs/faq)
- **Decision:** send data without opting out. Everything in this project is public or synthetic, so it does no harm if Voyage keeps it or trains on it.
- Opting out needs a payment method and an Admin. It covers content sent after the opt-out; earlier content is deleted only on request.
- Private or sensitive data: add a payment method and opt out before sending anything, or use a compliant service.
- Without a payment method the limits are 3 requests and 10,000 tokens a minute (Voyage's own 429 message, 2026-12-22; the rate limits page does not state them). **Decision:** no card for now. Ingest sends small requests and waits on 429.

## What gets embedded
- **Decision:** the document title plus the passage is embedded; only the passage is stored. A passage from the middle of a 10-K often does not name the bank.
- Phase 3: measure retrieval without the title to show what it added.
- Free tokens do not apply to the Batch API.

## Switch when
- Phase 3, 150+ labeled questions: compare `voyage-4-lite`, `voyage-4`, `voyage-4-large` and one local model on recall@10 per tenant. Changing to the local model means re-embedding.
- A rule that data cannot leave: self-host.

## Interview answer
"I started with a hosted embedding model because it behaved the same locally and in the cloud and cost almost nothing at my size. For data that can't leave, I'd self-host, and also have to deal with the answer model."
