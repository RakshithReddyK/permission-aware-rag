# ADR 004: Where traces go

**Status:** accepted, 2026-12-22 (phase 1 plan). Not yet built.

## Decision
Langfuse Cloud, free plan.

## Why
The [self-hosted minimums](https://langfuse.com/self-hosting/configuration/scaling) add up to about 21 GiB. The laptop has 18 GB and Docker has about 8.

## Rejected
Self-hosting Langfuse.

## Rules
Traces carry IDs, counts, tokens, cost, prompt version and refusal reason. No passage or question text.

## Not checked
Free-plan limits (check at step 10).

## Switch when
Trace data may not leave the machine or cloud account: self-host on a larger machine.
