# ADR 004: Where traces go

I send traces to Langfuse Cloud on its free plan.

I chose this on 2026-12-22, and the code is in `src/rag/tracing.py`.

I'd have preferred to host Langfuse myself, but its [stated minimums](https://langfuse.com/self-hosting/configuration/scaling) add up to about 21 GiB. My laptop has 18 GB and Docker gets about 8.

## What goes into a trace

IDs, counts, tokens, cost, the prompt version and the reason for a refusal. No question, document or answer text.

## How I make sure of that

- Each step records only the type of an error. OpenTelemetry's usual approach also saves the error message and stack trace, which can contain what the user typed.
- A private tracer and a filter stop other libraries' data being sent.
- `tests/test_tracing.py` reads what would be sent and looks for question, document, answer, token and error text.

Voyage's token counts and the command-line tools aren't traced.

## Free plan limits

From the [pricing page](https://langfuse.com/pricing), read on 2026-12-24: 50,000 units a month, 30 days of history, 1,000 ingestion requests a minute, no card.

Each trace and each step in it is one unit. In a live run on 2026-12-25, three requests (two that reached the model and one with a bad token) used 15 units. A logged-in request is 6 units, so about 8,300 requests a month. A bad token is 3.

Because traces disappear after 30 days, any evidence I want to keep for evaluations has to be saved in the repo.

## When I'd change it

If trace data couldn't leave my machine or cloud account, I'd host Langfuse myself on a bigger machine.
