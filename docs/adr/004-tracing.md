# ADR 004: Where traces go

**Status:** (`src/rag/tracing.py`)

## Decision
Langfuse Cloud, free plan.

## Why
The [self-hosted minimums](https://langfuse.com/self-hosting/configuration/scaling) add up to about 21 GiB. The laptop has 18 GB and Docker has about 8.

## Rejected
Self-hosting Langfuse.

## Rules
Traces carry IDs, counts, tokens, cost, prompt version and refusal reason. No passage or question text.

## Free-plan limits
From the [pricing page](https://langfuse.com/pricing), read 2026-12-24: 50,000 units a month, 30 days of data access, 1,000 ingestion requests a minute, no card.
Each trace and each observation is one unit. Live run, 2026-12-25: three requests (two through the model, one bad token) made 3 traces and 12 observations, 15 units.
A request that gets past login is 6 units, so about 8,300 requests a month; a bad token is 3.
Traces disappear after 30 days, so evaluation evidence has to be saved in the repo.

## How the rules are enforced
- Spans are made with explicit parents and record only an error's type name. OpenTelemetry's usual context manager also records the exception message and stack trace.
- A private tracer provider and a filter mean spans from other libraries are not exported.
- `tests/test_tracing.py` checks the exported spans for question, passage, answer, token and exception text.

## Not traced
Voyage token counts, and the command-line tools.

## Switch when
Trace data may not leave the machine or cloud account: self-host on a larger machine.
