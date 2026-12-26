# ADR 003: Embedding model

I use Voyage's hosted API with `voyage-4` at 1,024 dimensions. It's a starting point, and I'll test it against alternatives in phase 3.

I picked it on 2026-12-22. It's now in use for every passage and question, but I haven't compared its quality with anything yet.

## Why

- It behaves the same on my laptop and on AWS, and there's no model server to run.
- It costs almost nothing at my size: [200 million tokens are free](https://docs.voyageai.com/docs/pricing), then $0.06 per million. Even 50 million tokens would be about $3.
- Voyage says its [4-series models share one embedding space](https://docs.voyageai.com/docs/embeddings), so I could change the model used for questions without re-embedding the documents. I haven't tested that.
- 1,024 dimensions is under the 2,000 limit for an HNSW index, in case I add one later (ADR 002).

## What else I considered

| Option | Why not |
|---|---|
| `voyage-4-nano`, run locally | A smaller model, and a model server to run everywhere |
| Ollama `qwen3-embedding:0.6b` | Free and self-run, but on AWS it needs its own server, probably without a GPU. Still a reasonable alternative |
| Ollama `embeddinggemma-2:270m` | The same trade-off, with 768 dimensions and an 8K input limit |
| OpenAI `text-embedding-3-small` | Nothing I tested suggests it's better |
| `voyage-finance-2` | Only helps the bank tenant, and two models add complexity |

I haven't compared any of these on my own documents.

## The downsides

- Passages and questions leave my machine. That's fine for public filings and synthetic users. If data couldn't leave, I'd host the embeddings myself, and remember that Claude also receives text when it writes answers.
- If Voyage is down, search stops.

## Data terms and limits

I read [Voyage's FAQ](https://docs.voyageai.com/docs/faq) on 2026-12-22 and chose to send data without opting out of training. Everything here is public or synthetic, so it does no harm if Voyage keeps it. Opting out needs a payment method and an admin, only covers what you send afterwards, and earlier content is deleted only if you ask. For private data I'd add a card and opt out before sending anything, or use a service that meets the requirement.

Without a card the limit is 3 requests and 10,000 tokens a minute. That comes from Voyage's own error message, not its rate limits page. I haven't added a card, so loading sends small requests and waits when told to.

## How I use it

- Each passage stores the model name and dimension that produced it.
- Documents and questions are marked as such (`input_type`).
- Over-long text raises an error instead of being silently cut (`truncation=False`).
- The key lives in `.env` and is never logged or traced.
- I embed the document title together with the passage but store only the passage, because a passage from the middle of a filing often doesn't name the bank. In phase 3 I'll measure what the title adds.

## When I'd change it

In phase 3, with 150 or more labelled questions, I'll compare `voyage-4-lite`, `voyage-4`, `voyage-4-large` and one local model on recall@10 for each tenant. Moving to the local model would mean re-embedding everything. I'd also self-host if a rule said data can't leave.
