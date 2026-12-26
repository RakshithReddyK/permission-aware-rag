# ADR 006: Getting data into a new cluster

A new cluster starts with an empty database. I copy my development database into it, then run the loading job (ADR 005) on top. The job skips unchanged documents and embeds only the ones that changed.

I chose this on 2026-12-26, and `deploy/up.sh` does it. The copy includes documents, permissions, passages, and the synthetic users with their token hashes, so the same demo tokens work in both places.

## Why

Without a payment card, Voyage allows 3 requests and 10,000 tokens a minute. My documents come to roughly 680,000 tokens, so loading them from scratch takes over an hour.

## What else I considered

- **Let the job embed everything in the cluster.** It would show the whole pipeline running there, but cost me over an hour on every new cluster.
- **Just copy the data.** The loading job would then never run in Kubernetes.

The catch is that I haven't shown a full load from an empty database inside the cluster.

## When I'd change it

Once my Voyage account has a payment card, or when I need to show a rebuild from nothing (phase 7).
