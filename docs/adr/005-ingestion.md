# ADR 005: How documents are ingested in phase 1

**Status:** accepted, 2026-12-22 (phase 1 plan). Not yet built.

## Decision
One re-runnable Kubernetes Job.

## Why
The corpus is fixed and small, and there are no uploads. Re-running the Job covers retries.

## Rules
- Documents are versioned.
- A new version removes the old chunks in one transaction.

## Rejected
Queue and worker.

## Switch when
Users upload documents, or a failed run can no longer simply be re-run.
