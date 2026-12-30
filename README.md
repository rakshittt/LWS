# LWS cost gateway

For the **invite-only Vercel and Railway pilot**, follow the
[hosted deployment guide](deploy/HOSTED_PILOT.md). Start with billing exports
on Neon and add passive reporting while keeping existing provider calls in place.
Integrators should open `/docs` on the hosted console: join the workspace, import
the bill, create a feed token, and POST usage metadata from the application server.
The feed token identifies the workspace and maps receipts to that dashboard.
Python and TypeScript can download `/sdk/python/lws.py` or `/sdk/typescript/lws.ts`.
Any other language can use the HTTP examples at `/docs#languages`.

For the self-hosted financial accountability pilot, start with the
[local billing and passive reporting guide](deploy/FINANCIAL_ACCOUNTABILITY.md).
It covers the offline correction replay, API and CSV billing, the isolated
collector, SDK callbacks, immutable comparisons, correction approvals, verification and rollback.

LWS makes every LLM call accountable: which endpoint was hit, how many tokens
were used, and what it cost. **LWS Cloud** is a hosted BYOK SaaS—customers
bring OpenAI or Anthropic keys; apps call your shared gateway with an LWS key;
the console shows endpoint / tokens / $ per call. The same stack also runs
locally and in self-hosted deployments.

Primary path: `/docs#cloud` — two steps (sign up → connect: BYOK + mint in one
submit → Finance). Local and enterprise self-host setup are under `/docs#solo`
and `/docs#enterprise`.

The Go gateway handles inference, BYOK credential resolution, usage capture,
and Redis budget checks. A Python worker batch-writes the ledger to Postgres.
The FastAPI admin app is the control plane (auth, vault, key minting, console).
The repository is a modular monolith: one Postgres ledger, shared Python
packages under `lws/`, and the process split described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Hosted BYOK (SaaS)

Official data plane: **Neon** (Postgres) + **Upstash** (Redis over `rediss://`).

Link the intended Neon project and branch, then pull the connection settings
into `.env.local` to keep them separate from the application secrets in
`.env`. LWS uses the pooled `DATABASE_URL` for the app and the direct
`DATABASE_URL_UNPOOLED` for schema migrations. Set `GW_REDIS_URL`,
`LWS_CREDENTIALS_KEY`, and `LWS_SESSION_SECRET` in `.env` or the service
environment. [Neon connection pooling](https://neon.com/docs/connect/connection-pooling)

```sh
neon env pull --file .env.local
npm run build
npm start
```

For Docker, pass both env files to the cloud Compose configuration:
`docker compose --project-directory . --env-file .env --env-file .env.local -f deploy/compose/compose.saas.cloud.yaml up -d --build --wait`.

For a local Postgres and Redis stack:
`docker compose --project-directory . -f deploy/compose/compose.yaml -f deploy/compose/compose.saas.yaml up -d --build --wait`
(set local `DATABASE_URL` / `GW_REDIS_URL` / `LWS_DB_PASSWORD`).

`LWS_COOKIE_SECURE=auto` keeps sessions working on local `http://` and sets
Secure cookies when `LWS_PUBLIC_API_BASE` is `https://…`. Terminate TLS (and
HSTS) in front of gateway `:8080` and admin `:8090` in production. Optional
billing: `docker compose --project-directory . -f deploy/compose/compose.saas.cloud.yaml --profile billing run --rm reconcile-openai`.

Smoke: `./scripts/smoke_saas.sh`.

## Run locally

Use Go 1.27.4, Python 3.13 and uv. Set `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
or both through your shell or secret manager. Generate a gateway key for local
development.

```sh
export GW_API_KEY="$(openssl rand -hex 32)"
GW_DEBUG=1 go run ./cmd/gateway
```

Point an OpenAI client at `http://127.0.0.1:8080/v1` or an Anthropic client at
`http://127.0.0.1:8080`. Use your gateway key in the SDK. The gateway replaces
it with the provider credential in the outgoing request. For example:

```sh
curl http://127.0.0.1:8080/v1/chat/completions \
  -H "Authorization: Bearer $GW_API_KEY" \
  -H 'Content-Type: application/json' \
  -H 'X-Gw-Customer: customer-42' \
  -H 'X-Gw-Feature: support' \
  -d '{"model":"gpt-5.4-mini","messages":[{"role":"user","content":"Say hello"}]}'
```

Headers also accept `X-Gw-Team`, `X-Gw-Run-Id` and `X-Gw-Env`. Supply
a stable run ID to apply run limits across calls. Empty or absent attribution
can be represented by omitting the header. The ledger uses `unattributed`
for those dimensions. Set `GW_TAG_HMAC_KEY` to a high-entropy secret to
pseudonymize tag values before writing events. Match budget policy values
against the original tags.

### Connect an OpenAI-compatible provider

Use `GW_COMPAT_ROUTES_FILE` to enable named Chat Completions routes alongside
OpenAI and Anthropic. Start with `config/providers.example.json` and keep the
entries you want. Each entry supplies a lowercase route `id` and the upstream
OpenAI SDK `base_url`, including its API prefix. Put bearer credentials in
the variable named by `api_key_env`. Leave that field out for a keyless
self-hosted endpoint.

```sh
export GW_COMPAT_ROUTES_FILE=config/providers.example.json
go run ./cmd/gateway
```

An OpenAI SDK pointed at `http://127.0.0.1:8080/providers/gemini/v1` sends
Chat Completions through the configured Gemini endpoint. Use the gateway
key as the client's API key and an upstream model ID in the request.
The route ID appears in request metadata and the console provider filter.
Browse documented base URLs at `http://127.0.0.1:8090/providers`.

Compatible routes forward JSON and SSE and capture standard usage returned
by the provider. Enable `request_stream_usage` only if the upstream accepts
`stream_options.include_usage`. Cost stays null by default. After verifying
the provider's usage and rates, add matching price-book entries keyed by the
route ID and set `standard_usage_rates` on that route. Hard-spend policies
reject compatible calls because their reservation bounds are unsupported.
Provider billing imports use the native OpenAI and Anthropic adapters.

### Enable Redis and Postgres

Set `LWS_DB_PASSWORD` once for the local Postgres volume. The example uses
a URL-safe generated value. Run the migration, then keep the writer and
gateway running in separate shells with the same relevant environment.

```sh
export LWS_DB_PASSWORD="$(openssl rand -hex 18)"
export GW_REDIS_URL=redis://127.0.0.1:16379/0
export DATABASE_URL="postgresql://lws:$LWS_DB_PASSWORD@127.0.0.1:15432/lws"
docker compose --project-directory . -f deploy/compose/compose.yaml up -d --wait
uv sync --locked
uv run --locked python -m lws.ledger --migrate
uv run --locked python -m lws.ledger
```

In the gateway shell:

```sh
export GW_REDIS_URL=redis://127.0.0.1:16379/0
export GW_BUDGETS_FILE=config/budgets.example.json
export GW_LOOP_HMAC_KEY="$(openssl rand -hex 32)"
go run ./cmd/gateway
```

`GW_KEYS_JSON` can configure multiple virtual keys with `id`, `project_id`,
and a lowercase hexadecimal `sha256` digest of each secret. `GW_API_KEY`
supplies the development key in project `local`. Policies match by project
and scope. A value of `*` creates an independent counter for each matching
customer, feature, virtual key or run. Windows are UTC day, UTC month, or
run. Run counters expire after roughly 24 hours of inactivity. Replicas need
the same loop HMAC key and policy version, and a private spool directory per
instance. Without Redis, fail-open policies forward traffic and strict
policies return 503. With Redis configured, a strict policy checks a
five-second writer heartbeat. Budget exhaustion and run caps return 429.

The Redis admission script reserves a model's maximum supported input cost
and the bounded output cost before forwarding. Documented higher context
rates are included. Redis stores integer nano-USD, rounded up from the
ledger's exact pico-USD. Reserve against a standard direct-provider account
with the bundled prices. Unknown billed features or account-specific terms
require an explicit price-book review before using hard caps. For GPT-6.2 Sol,
use an explicit supported service tier such as `default` on hard-budgeted
requests because the starter price book omits Ultrafast. A failed or
interrupted request with unknown usage retains its reservation until the
window expires. A hard budget can therefore block a call that would turn out
to fit.

The gateway queues only metadata and allowlisted usage counts. On Redis
publication failure it uses a private, bounded metadata spool at
`.local/spool` (override with `GW_SPOOL_DIR`). Queue or disk saturation can
drop events and emits a drop counter in the logs. The ledger writer commits
before acknowledging Redis. It registers immutable price versions by SHA-256.
Keep gateway and worker price directories in sync and keep old snapshots
available while older events are pending.

### Inspect the ledger

```sh
psql "$DATABASE_URL" -c 'SELECT provider, customer, cost_status, cost_pico_usd FROM requests ORDER BY started_at DESC LIMIT 10'
```

The bundled `prices/v0.1.yaml` covers a starter set of models and tiers.
Exact model and tier matches use the provider's reported counts, including
cached input and the provider's cache-write lifetimes. Reasoning is a
breakdown of output on the supported models. Missing usage, missing rates,
and unsupported billed features have null costs and distinct statuses.
Batch rates can be tested directly through the price book. A Responses
background job can be forwarded, with usage pending if the create response
has no usage. This milestone meters synchronous and SSE create responses.

### Audit request costs and delivery

Apply `uv run --locked python -m lws.ledger --migrate` before deploying
the updated writer and admin app. In the console's **Requests** view, search by
the gateway request ID or the upstream provider's request ID. The detail shows
the gateway project, configured provider account, attribution tags, usage,
and the version and SHA-256 of the price book. New priced rows show exact
component charges in USD. Each charge is provider-reported tokens multiplied by
the selected rate. One pico-USD is one trillionth of a dollar. Older requests
can be traced using their saved usage and price version.

The **Overview** counts persisted rows, customer-tagged rows, and rows inserted
more than five minutes after the gateway recorded completion. Older rows with
unknown delivery timing are counted separately. This view covers the selected
providers and UTC start days.

Set `GW_METRICS_TOKEN` to a dedicated secret before starting the gateway.
Scrape the authenticated endpoint from your monitoring network.

```sh
curl -fsS -H "Authorization: Bearer $GW_METRICS_TOKEN" http://127.0.0.1:8080/metrics
```

The gateway exposes per-process forwarded start and finish counters, publisher
queue depth, and observed drops. Redis stream depth and oldest entry age
describe the shared backlog, so take one sample per stream across replicas.
Use matching traffic and time windows when comparing forwarded counts with
the ledger. A process crash can lose events before a drop is counted.

### Reconcile daily provider spend

Start the local Postgres from Compose and run the migrations. Provider-only
mode works with the Go gateway and ledger writer offline.

```sh
docker compose --project-directory . -f deploy/compose/compose.yaml up -d --wait postgres
uv run --locked python -m lws.ledger --migrate
```

Set `LWS_OPENAI_PROJECT_ID` and inject `OPENAI_ADMIN_KEY` into the billing
worker's environment for OpenAI. For Anthropic, set
`LWS_ANTHROPIC_WORKSPACE_ID` and inject a Console organization admin key as
`ANTHROPIC_ADMIN_KEY`. Give billing credentials only to the reconciliation
worker. The provider filters are OpenAI project costs and Anthropic Messages
API costs for a dedicated Console workspace.

```sh
uv run --locked python -m lws.billing openai
uv run --locked python -m lws.billing anthropic
```

Schedule the command for each configured provider daily. The default window
refreshes the last seven closed UTC days. Pass `--start-day YYYY-MM-DD` and
`--end-day YYYY-MM-DD` for a range of up to 31 closed days. The end date is
exclusive. Each attempt records its result in `reconciliation_runs`. Complete
imports append daily revisions, including missing days, and update the latest
eligible amounts in `provider_daily_costs`. The importer keeps the last usable
total when a refresh fails, omits the amount, or has an older freshness watermark.

Once the gateway sends requests to that billing scope, set its
`GW_OPENAI_ACCOUNT` or `GW_ANTHROPIC_ACCOUNT` to a dedicated alias. Run the
import with that alias and the first full UTC date of comparable traffic.

```sh
uv run --locked python -m lws.billing openai \
  --ledger-account pilot-openai --ledger-since YYYY-MM-DD
```

Keep the alias, provider scope and effective date consistent on subsequent
runs. Use a new alias when moving to a different provider scope. The worker
compares against the gateway request start day in UTC. Recent days show
provisional totals until an import occurs at least 24 hours after day close
and the Anthropic watermark, when applicable, reaches the end of the day.
For positive provider totals, LWS flags gaps strictly over 2% once the day is
ready. A verified zero total with positive ledger spend and a negative net
provider amount each have their own status. The source reports cover scoped
OpenAI project costs and Anthropic Messages costs after discounts and before
credits. [OpenAI Costs API](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/costs) · [Anthropic Cost Analytics API](https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api#cost-endpoint)

#### Inspect a billing revision

Select a UTC day in **Reconciliation**, then open **Revision history**.
Each run link opens the original provider amount, cost basis, import window,
freshness, and the scoped ledger comparison recorded for that run. The detail
shows priced request coverage, ledger spend without a customer tag, and the
signed provider-minus-ledger difference. Organization-wide charges without a
project or workspace allocation are outside these scoped imports. Use the
unexplained difference and any recorded discounts as evidence for an investigation.

Billing issues copy the selected revision and link back to it by provider,
scope, UTC day, and run. An investigator can open an issue directly from a
historical flagged revision.

To catch missing web calls or jobs even when the bill matches, follow the
[local coverage check](deploy/FINANCIAL_ACCOUNTABILITY.md#verify-web-calls-and-background-jobs)
after migration 014. The optional `--record-coverage` flag saves counts for
Finance and keeps the independent list of attempt IDs out of the dashboard.

When upgrading an existing install, pause billing jobs, apply the migrations,
and resume them with the updated worker. The migration archives the latest
provider rows and matching historical comparisons still available in Postgres.
Earlier totals already replaced by previous versions of the worker are
unavailable unless saved in an issue or a backup.

For a dedicated reconciliation login, grant the additional privileges below
alongside its existing latest-table and run permissions. The revision tables
use insert and read grants for that login.

```sql
GRANT SELECT ON console_billing_scopes, reconciliation_ledger_scopes TO lws_importer;
GRANT SELECT, INSERT ON provider_daily_cost_revisions,
    daily_ledger_comparison_revisions, ledger_revisions, ledger_members, ledger_comparisons TO lws_importer;
GRANT SELECT ON billing_source_selections, billing_csv_heads TO lws_importer;
GRANT SELECT (provider, provider_account, project_id, start_day_utc, cost_status,
    cost_pico_usd, customer, finished_at, attempt_id, price_version, price_sha256, cost_evidence)
    ON requests TO lws_importer;
-- For independent manifest checks only
GRANT SELECT (start_day_utc, attempt_id, delivery_id) ON reporting_receipts TO lws_importer;
-- Only the operator running recompare --record-coverage needs the following grant
GRANT SELECT, INSERT ON ledger_coverage_checks TO lws_importer;
```

Open `http://127.0.0.1:8090/console?view=reconciliation` to see the signed-in
project’s imported billing totals and their revision history.

#### Start the dashboard

Run `uv run --locked python -m lws.ledger --migrate` to install the
console access tables. Use a dedicated Postgres login for the admin service.
With the database admin connection, create the role, set its password at the
prompt, and grant it read access to the workspace and report tables.

```sql
CREATE ROLE lws_report LOGIN;
\password lws_report
GRANT USAGE ON SCHEMA public TO lws_report;
GRANT SELECT ON console_workspaces, console_projects, console_memberships,
    console_project_access, console_billing_scopes TO lws_report;
GRANT SELECT ON provider_daily_costs, provider_daily_cost_revisions,
    daily_ledger_comparison_revisions, reconciliation_runs,
    billing_csv_heads, billing_source_selections, reporting_feed_health,
    ledger_revisions, ledger_comparisons, ledger_coverage_checks, accounting_requests,
    price_versions, corrections TO lws_report;
GRANT SELECT ON requests, reservations TO lws_report;
```

Seed the pilot workspace and use the exact project ID configured in
`GW_KEYS_JSON`. `GW_API_KEY` uses the project ID `local`. Use the stable,
issuer-qualified subject supplied by the identity proxy for each membership.

```sql
INSERT INTO console_workspaces VALUES ('pilot', 'Pilot workspace');
INSERT INTO console_projects VALUES ('local', 'pilot', 'Production');
INSERT INTO console_memberships VALUES ('pilot', 'company-idp:001', 'investigator');
INSERT INTO console_project_access VALUES ('pilot', 'company-idp:001', 'local');
INSERT INTO console_billing_scopes VALUES ('openai', 'proj_pilot', 'local');
```

Use the dedicated provider project or workspace ID for each mapping. Keep
gateway project IDs globally unique and retain their owning workspace.
Workspace admins can read all projects in their workspace. Investigators and
viewers need an explicit project grant. A provider import login that uses
ledger comparison needs `SELECT` on `console_billing_scopes`. Rerun imports
with `--ledger-account` after mapping a scope to generate project-scoped gaps.
Previously imported provider totals remain viewable under that mapping.

For **LWS Cloud** (`LWS_MODE=saas`), skip the identity proxy: users sign up and
sign in with email/password; the session cookie scopes the console to their
workspace/project. Set `DATABASE_URL`, `LWS_CREDENTIALS_KEY`, and
`LWS_SESSION_SECRET`, then run `python -m lws.console`.

For **enterprise self-host**, set `LWS_DASHBOARD_DATABASE_URL` to the report
login connection. Configure the customer’s identity proxy to authenticate
requests to `/console`, `/report`, and `/api/`. After authentication, it must
remove client-supplied `X-LWS-Subject` and `X-LWS-Proxy-Token` headers and set
exactly one of each. Set `X-LWS-Subject` to the authenticated issuer-qualified
subject. Set `X-LWS-Proxy-Token` to a dedicated random secret, shared with the
admin service as `LWS_DASHBOARD_PROXY_TOKEN`. Keep the console upstream private
and protect the connection from the proxy to the console. Exclude both headers
from logs. Set `LWS_DASHBOARD_HOSTS` to comma-separated console hostnames if the
proxy passes the original host. Open `/console` through the identity proxy.

```sh
uv run --locked --extra admin python -m lws.console
```

#### Investigate a spend change

Open `http://127.0.0.1:8090/console?view=investigate` and sign in to a project
that has recorded traffic. Filter by feature or environment and drill into a
contributor to inspect individual calls and their charge evidence. Priced
spend, coverage, and unattributed spend reflect all requests matching the
selected filters across pages.

Live comparisons default to the last seven closed UTC days and the seven days
before them. Choose equal windows of 1–31 days within the last 366 days. The
CSV includes exact pico-USD totals and up to 100 contributors. Billing gaps stay
in **Reconciliation**, where provider imports and stored comparisons are
scoped to the selected project.

#### Track and resolve spend issues

Apply the writer migrations and grant the console login read access to the
issue inbox, evidence, and history. Give issue actions a separate Postgres
login on the same database and set its connection as `LWS_ISSUES_DATABASE_URL`.

```sql
GRANT SELECT ON spend_issues, issue_evidence, issue_events TO lws_report;

CREATE ROLE lws_issue_writer LOGIN;
\password lws_issue_writer
GRANT USAGE ON SCHEMA public TO lws_issue_writer;
GRANT SELECT ON console_workspaces, console_projects, console_memberships,
    console_project_access TO lws_issue_writer;
GRANT SELECT, INSERT ON spend_issues, issue_events TO lws_issue_writer;
GRANT UPDATE (owner_subject, status, resolved_at, updated_at, version)
    ON spend_issues TO lws_issue_writer;
GRANT INSERT ON issue_evidence, issue_exports TO lws_issue_writer;
```

An investigator or admin selects **Create issue** on a spend contributor or
flagged billing day. Use **Issues** to assign an investigator with access to
the same project, add an operational note, resolve with a reason, or reopen.
Viewers can inspect issues and export their evidence. Shared links carry the
workspace and project and are checked against the receiving user's access.
Keep the console behind the same authenticated identity proxy used for the
investigation view.

Spend issues save exact comparison totals, filters, coverage, and up to the
first 50 request records from each selected window with usage and price
references. Billing issues save the flagged day, amounts, cost basis, and
original import run. The project-scoped JSON export contains the saved
snapshot and issue history. Each export records its actor, time, and issue
revision in `issue_exports`.

For API retries, send the same UUID `Idempotency-Key` with the same body.
Send `expected_version` when changing an issue. A stale revision returns
HTTP 409 so the operator can review the latest history before retrying.
Issue records and manually written notes are retained in Postgres. Include
the issue and export audit tables in workspace backup and retention policies
and keep prompts, responses, and credentials out of operational notes.

The product site is at `http://127.0.0.1:8090/`. Its product, provider
directory, security, docs, and changelog pages are public. Workspace data
requires sign-in.
The site and console serve the [vendored fonts and icons](lws/console/static/ASSETS.md) locally.

## Deploy a release

Use the [Helm chart](deploy/helm/lws) for self-hosted Kubernetes and the
[operations guide](deploy/OPERATIONS.md) for signed image verification, Secret
names, migration, monitoring, backup, restore, and rollback. The tag-triggered
release workflow publishes digest-pinned images and SPDX SBOMs after the
verification workflow passes.

## Verification by increment

| Increment | Command and check |
| --- | --- |
| OpenAI non-streaming | `go test ./internal/proxy ./internal/pricing` checks provider error and response bytes, tag isolation, cached input, reasoning, and unknown prices. |
| OpenAI SSE | `go test ./internal/proxy -run 'TestOpenAIStreams\|TestEventReader'` checks that bytes arrive before the provider finishes, usage is captured, and explicit Chat usage opt-outs are honored. |
| Anthropic Messages | `go test ./internal/proxy ./internal/pricing` checks forwarding of cache controls, tools and thinking, cumulative usage, and the long-context boundary. |
| Redis budgets | `go test -race ./internal/budget ./internal/events` uses a temporary `redis-server` to check concurrent admission, repeat detection, settlement, outage behavior and spool replay. |
| Postgres writer | `LWS_INTEGRATION=1 uv run --locked python -m unittest lws.ledger.test_worker -v` uses temporary Redis and Postgres instances to check commit-before-ack replay and database outage recovery. Needs `redis-server`, `initdb` and `pg_ctl` on PATH. |
| Daily reconciliation | `LWS_INTEGRATION=1 uv run --locked --extra admin python -m unittest lws.billing.test_worker -v` replays both providers over loopback and exercises temporary Postgres, exact cost units, late ledger rows, scope isolation, provisional days, and the dashboard's read-only login. Needs `initdb` and `pg_ctl` on PATH. |
| Request cost evidence | The Go proxy and pricing tests reproduce cached and reasoning-token charges, exercise long-context rates, and check that interrupted and unsupported attempts have no charge evidence. The writer replay below verifies the price-book hash, stored charge breakdown, idempotent recovery, and authenticated gateway metrics. |
| Spend investigation | `LWS_INTEGRATION=1 uv run --locked --extra admin python -m unittest lws.billing.test_worker.PostgresReplayTests.test_investigation_paginates_exact_amounts_and_denies_cross_project_access -v` recomputes the seeded comparison from Postgres, checks the Acme drill-down across pages, and tests sign-in and access denials for queries, request links, and CSV exports. |
| Spend issues | `LWS_INTEGRATION=1 uv run --locked --extra admin python -m unittest lws.billing.test_worker.PostgresReplayTests.test_issue_workflow_preserves_evidence_and_serializes_retries -v` verifies assignment, notes, resolution, reopening, Idempotency-Key replay, a concurrent update race, saved evidence after a provider refresh, and viewer and cross-project access checks. |
| Billing revisions | `LWS_INTEGRATION=1 uv run --locked --extra admin python -m unittest lws.billing.test_worker.PostgresReplayTests.test_versioned_import_replays_for_both_providers -v` checks late revisions, incomplete pagination, adjustments, the 2% boundary, zero baselines, and access to a pinned snapshot. Verify one approved provider scope during the pilot. |

The writer suite can also start a locally built gateway and verify one request
using the entire gateway → Redis → Postgres flow.

```sh
mkdir -p .local
go build -o .local/gateway ./cmd/gateway
LWS_INTEGRATION=1 LWS_GATEWAY_BIN="$PWD/.local/gateway"   uv run --locked python -m unittest lws.ledger.test_worker -v
```

The opt-in loopback check compares direct and proxied p99 for JSON response
completion and SSE first body byte with the mock provider at a scheduled
1,000 requests per second.

```sh
LWS_LATENCY_TEST=1 go test ./internal/proxy -run '^TestLocalLatency$' -count=1 -v
```

Set `LWS_LATENCY_REDIS_URL` to a dedicated local Redis database to include a
hard budget in the measurement. Set `LWS_LATENCY_RPS` to rehearse another
scheduled rate. Any non-success HTTP response fails the run. Follow the
[first-customer pilot runbook](deploy/PILOT.md) to measure delivery and
verify the full finance workflow.
