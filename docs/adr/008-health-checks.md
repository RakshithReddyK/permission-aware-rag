# ADR 008: How Kubernetes knows the API is working

I use two checks. For readiness, `GET /readyz` runs one query on the database. For liveness, Kubernetes only checks that the port is open.

I chose this on 2026-12-26.

They're separate because they answer different questions. Readiness asks whether this copy can serve requests right now. Liveness asks whether it should be restarted, and a database outage isn't a reason to restart a healthy API.

Neither check calls Voyage or Claude, and `/readyz` needs no login and returns no details.

## What else I considered

- **Only checking the port.** The API would look healthy while every request failed.
- **A page that always says OK.** It proves little more than the port check.

## The trade-off

I run one copy of the API. When the database is down, that copy is marked not ready, so users get a connection error instead of the API's own "try again" message.

## When I'd change it

If the readiness query itself started causing failures under load.
