# ADR 005: How documents get loaded

I load documents with a single Kubernetes Job that's safe to run again.

I chose this on 2026-12-22, and it's in `deploy/job.yaml`.

The documents are a small, fixed set and nobody uploads anything. If a run fails, I run it again, so I don't need a queue and a worker yet.

## How it behaves

- Each document is stored with its version number.
- When a document changes, its old passages are replaced in one transaction.
- Unchanged documents aren't embedded again.

## When I'd change it

I'd add a queue and a worker once users upload documents, or when rerunning a failed job stops being good enough.
