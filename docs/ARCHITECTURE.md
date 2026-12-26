# LWS architecture

LWS is a modular monolith: one repository, one Postgres ledger, and a small set of processes that share that ledger. Redis is a delivery and budget bus. It is not a service boundary.

## Why this shape

The product records exact LLM spend, reconciles provider bills, and lets Finance investigate and correct history. Those workflows share tables, grants, and integer pico-USD math. Keeping them in one schema avoids distributed transactions. The processes stay separate because they have different latency, privilege, and lifecycle needs.

| Process | Runtime | Role |
| --- | --- | --- |
| Gateway | Go, `:8080` | Proxy OpenAI, Anthropic, and compatible routes; reserve Redis budgets; publish attempt metadata |
| Collector | Go, `:8091` | Accept private usage reports; never call a model |
| Ledger writer | Python | Consume Redis streams and commit ledger rows before acknowledging |
| Console | Python FastAPI, `:8090` | Marketing site, SaaS auth, investigation, issues, billing UI, corrections |
| Billing jobs | Python CLI / CronJob | Import provider costs and compare them with the ledger |
| Replay | Go CLI | Recompute a saved day from a price book with no database or network |

Release images stay `gateway`, `worker`, and `console`. The worker image also carries the collector and replay binaries.

## Data ownership

Postgres is the system of record for:

- Ledger: `requests`, `reservations`, `price_versions`
- Direct reporting: feeds, receipts, outcomes
- Billing: provider daily costs, revisions, comparisons, coverage checks
- Console access and SaaS: workspaces, memberships, accounts, BYOK credentials, gateway keys
- Finance workflow: spend issues, corrections, finance events

Privilege is split by database login (`lws_report`, `lws_importer`, `lws_issue_writer`, `lws_finance`, and related grants), not by separate databases.

Redis holds:

- `lws:attempts` from the gateway
- `lws:usage:v2` from the collector
- Budget reservation keys and Lua scripts
- Writer heartbeats used by strict budget policy

## Code layout

```
cmd/ + internal/     Go data plane
lws/db.py            Shared Postgres connect, repo root, migrations
lws/ledger/          Writer and direct ingest
lws/billing/         Import, compare, coverage, corrections
lws/console/         FastAPI control plane and UI
workers/             Compatibility shims for existing CLI and Helm commands
db/                  Migrations and grants
deploy/              Docker, Compose, Helm, operations docs
sdks/                Client reporters
```

Python packages import each other in-process. The console reads billing and ledger helpers directly. There is no HTTP API between writer, console, and billing.

## Runtime flow

```
Clients -> Gateway -> Redis lws:attempts -> Writer -> Postgres
Apps    -> Collector -> Redis lws:usage:v2 -> Writer --direct -> Postgres
Console -> Postgres
Billing jobs -> Provider admin APIs -> Postgres
Corrections -> Go replay -> Postgres ledger revisions
```

Gateway SaaS mode also reads API keys and encrypted provider credentials from Postgres. Ledger writes stay on the writer path.

## Compatibility

Existing commands such as `python -m workers.writer`, `python -m workers.admin`, and `python -m workers.reconciliation` continue to work through the `workers` shims. New code should import `lws.ledger`, `lws.billing`, `lws.console`, and `lws.db`.
