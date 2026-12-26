# ADR 007: Protecting the database inside the cluster

Each database login (`postgres`, `app`, `ingest`) has its own random password, kept in a Kubernetes Secret. The API only gets the `app` password, and the loading job only gets the `ingest` one.

I chose this on 2026-12-26. `deploy/kube_secrets.py` creates the passwords.

## What else I considered

- **No passwords,** like on my laptop. Any program in the cluster could then log in as `postgres` and skip row-level security entirely.
- **Passwords plus a network rule.** More to build and test, for little gain on a local cluster only I use.

## What this doesn't protect against

- Kubernetes Secrets are encoded, not encrypted, so whoever controls the cluster can read them.
- The API still tells the database which tenant and user are asking. Anyone who takes over the API can claim to be anyone.
- Connections inside the cluster aren't encrypted.

## When I'd change it

If other applications shared the cluster, or when it moves to AWS in phase 7, I'd add a network rule and a secrets manager.
