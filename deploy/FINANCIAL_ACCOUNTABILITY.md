# Financial accountability pilot

Run inside the customer's network. The billing console needs Postgres and an
identity proxy. Call reporting adds Redis, a dedicated writer process and the
private collector. The application retains its provider URLs, credentials and
responses. All examples below use isolated test data. Never send exports,
request data, connection strings or credentials to LWS support.

## 1. Reproduce the historical charge locally

From the repository root, use the pinned Go toolchain from `go.mod`.

```sh
go run ./cmd/replay testdata/replay/day.json testdata/replay/original.yaml testdata/replay/corrected.yaml
go test -mod=readonly ./cmd/replay ./internal/pricing
```

The replay reads a single-scope metadata file and two YAML books. It checks
the saved version, hash and original costs, then calls `pricing.Book.Cost`
twice with the same usage. Go's `*int64` is a nullable integer here. A nil
pointer is an unknown amount, and a pointer to zero is a measured zero.
A missing required token count leaves a row unresolved. An unreproducible
saved price stops the replay. All amounts are integer trillionths of a dollar.
Use a decimal-aware reader for large integers. No database connection or
publication path exists in this command.

| Synthetic check | Original | Proposed |
| --- | ---: | ---: |
| Eligible input at 100,000 tokens | $400 | $440 |
| Other tagged call | $450 | $450 |
| Untagged call | $100 | $100 |
| Known total | $950 | $990 |
| $1,000 bill minus total | $50 (5%) | $10 (1%) |

The independent calculation uses $4,000 and $4,400 per million eligible
input tokens. The second call costs $200 for ordinary input, $50 for cached
reads and $200 for output. Its reasoning tokens are already in output.
These deliberately synthetic prices exercise a large correction with three
calls. The remaining $10 is unexplained. A price correction is not savings.
Repeated previews should be byte identical. Rollback consists of discarding
the output. The CLI covers one base book and one day at a time.

## 2. Connect a dedicated billing scope

Back up the customer database and pause importers before an upgrade. On
a disposable database, configure `DATABASE_URL` and, if needed, the direct
migration connection in `LWS_MIGRATE_DATABASE_URL`. Never point rehearsal
commands at a live installation. Install the pinned dependencies and migrate.

```sh
uv sync --locked --extra admin
uv run --locked python -m lws.ledger --migrate
```

Follow the [console setup](../README.md#start-the-dashboard). Map the
dedicated scope in `console_billing_scopes` and give one named Finance user
an admin membership for this workspace. Only a pre-mapped scope can be
selected. Apply the new SELECT grants to existing report and importer roles.
The following grants are for an additional self-hosted billing writer.

```sql
CREATE ROLE lws_billing LOGIN;
GRANT USAGE ON SCHEMA public TO lws_billing;
GRANT SELECT ON console_workspaces, console_projects, console_memberships,
    console_project_access, console_billing_scopes, reporting_feeds TO lws_billing;
GRANT SELECT, INSERT ON billing_source_selections, reporting_cutovers,
    reconciliation_ledger_scopes, reconciliation_runs, provider_daily_cost_revisions,
    daily_ledger_comparison_revisions, ledger_revisions, ledger_members, ledger_comparisons TO lws_billing;
GRANT SELECT (provider,provider_account,project_id,start_day_utc,cost_status,
    cost_pico_usd,customer,finished_at,attempt_id,price_version,price_sha256,cost_evidence)
    ON requests TO lws_billing;
```

Set the password interactively with `\password lws_billing`. Provide its
connection to the admin service via `LWS_BILLING_DATABASE_URL`. Keep
`LWS_DASHBOARD_DATABASE_URL` read-only. The console requires a trusted
identity proxy that replaces both identity headers, a dedicated
`LWS_DASHBOARD_PROXY_TOKEN` and an allowed host. Prevent direct browser access
to the underlying admin listener. Leave the billing writer unset to disable
changes. This feature is for self-hosted mode.

```sh
LWS_MODE=dev uv run --locked --extra admin python -m lws.console
```

Open **Provider imports** in the signed-in console. Select API or CSV and a
UTC effective date. Each source decision applies until the next effective
date. A later decision at the same boundary supersedes the earlier one. Prior
dates retain the previous policy. The default is the existing API job.
Pre-migration runs retain unknown origin and do not establish a source
discrepancy. Read `/api/billing/sources` with workspace and project to review
the current selection and the latest 100 changes.

- **API sync** uses the existing scheduled `lws.billing` command
  and its scoped admin credential in the job environment. No key goes into
  the browser. A failed page leaves the last successful amount intact.
- **CSV** works without provider credentials. Normalize an export locally
  to the exact [OpenAI](../testdata/billing/openai.csv) or
  [Anthropic](../testdata/billing/anthropic.csv) fixture header. These are
  LWS templates. Native provider layouts still require customer validation.
  Use UTF-8, USD decimal amounts and one row per consecutive closed UTC day,
  up to 31 days and 64 KiB. Use exclusive midnight end times. OpenAI requires
  project cost. Anthropic requires Messages cost after discounts and before
  credits in dollars. Convert decimal cents to dollars once.
- Use the report's generation time and coverage timestamp in UTC with a
  trailing Z. Leave unknown timestamps blank. The OpenAI watermark must be
  blank. A day needs a refresh 24 hours after close. Claude also requires
  coverage through the end of the day. Unknown freshness stays provisional.
- Preview the exact scope, basis, day totals and earliest possible comparison.
  Confirmation resends the same file. The service checks identity and project
  again and stores normalized rows, author, timestamps and a fingerprint.
  It never saves an upload or its filename. The same file confirms once.
  Use **Reconciliation** to inspect revisions and download filtered results.

Verify a $1,000 API bill plus a comparable $1,040 file yields one $1,000
bill and a $40 source discrepancy. Changing primary to CSV gives $1,040.
A missing primary leaves the bill unavailable. Roll back by making another
effective-dated choice. Keep all source revisions for investigation.

## 3. Add private call reporting if desired

Use a dedicated scope without an existing gateway ledger mapping. Keep
gateway and direct accounting separate. Reserve the account alias
`direct:<scope_id>` for the collector. Register feeds using operator access
and the exact project and scope already mapped in the console.

```sql
INSERT INTO reporting_feeds (id,project_id,provider,scope_id,kind) VALUES
    ('records','local','openai','proj_pilot','records'),
    ('sdk','local','openai','proj_pilot','sdk');
```

Generate a distinct random reporting token per feed on site. Put only its
SHA-256 digest in the collector's `LWS_FEEDS_JSON` array. The application
receives only its own token via `LWS_FEED_TOKEN`. Never reuse provider or
gateway keys. Each array entry has the following shape.

```json
{"id":"sdk","project_id":"local","provider":"openai","scope_id":"proj_pilot","sha256":"<64 lowercase hex digits>"}
```

Use a different process for the direct writer. Give the writer the regular
ledger writer permissions for requests, partitions and price versions, SELECT
on the feed mapping and cutover tables and SELECT/INSERT on
`reporting_receipts` and `reporting_outcomes`. Use separate readiness files
if running the gateway writer alongside it. Configure both processes with
`GW_REDIS_URL`. Enable Redis persistence and a no-eviction policy. Only the
writer needs Postgres. Protect Redis so applications cannot bypass validation.

```sh
npm run build
uv run --locked python -m lws.ledger --direct
# In a separate terminal with only the local feed and Redis configuration
.local/bin/lws-collector
```

The listener defaults to `127.0.0.1:8091`. Use a private IP for
`LWS_COLLECTOR_ADDR` behind a customer TLS terminator and restrict ingress
to approved workloads. The collector reads `GW_PRICE_BOOK` or
`prices/v0.1.yaml`. Keep identical immutable YAML snapshots in the writer's
`GW_PRICE_DIR`. Earlier calls remain unpriced when the configured book does
not cover them. No inference key, budget store or proxy listener is required.

The collector expects a JSON array at `POST /v1/usage-events`, with a bearer
reporting token, at most 64 events and 256 KiB. It answers in input order
with `queued`, `rejected` or `retry`. A queued event reached Redis. The writer
checks the registered project and feed, commits receipts and requests in
Postgres and only then acknowledges the stream. Conflicts surface in feed
health. Retransmit the same ID only for delivery retries. The stream
`lws:usage:v2` applies backpressure at 100,000 queued events. The existing
gateway writer remains on `lws:attempts`.

### Existing records

Set `LWS_COLLECTOR_ORIGIN` and `LWS_FEED_TOKEN` in the local importer process.
Feed the following narrow JSONL shape to `uv run --locked python -m
sdks.python.import_records < approved-records.jsonl`. Use actual UTC timestamps
from the last 366 days. Each line must fit in 16 KiB.

```json
{"attempt_id":"1234567890abcdef1234567890abcdef","endpoint":"/v1/responses","requested_model":"gpt-5.4-mini","served_model":"gpt-5.4-mini","started_at":"2026-12-05T01:02:03Z","finished_at":"2026-12-05T01:02:04Z","stream":false,"status":"ok","tags":{"feature":"summary"},"usage":{"input_tokens":75,"output_tokens":1186,"output_tokens_details":{"reasoning_tokens":1024}}}
```

Map fields locally before export. Keep only opaque IDs and approved numeric
usage fields. No raw spans, prompts, outputs, arbitrary headers, emails,
tool arguments or free-form errors. The importer adds version 2 and derives
the provider from the endpoint. Missing tags become `unattributed`.
Use `request_id` to group retries and a new 32-character lowercase hex
`attempt_id` per observed provider attempt. A changed payload under the same
feed and ID is a conflict. Calls without reliable usage remain unresolved.

### Activation and rollback

Check **Provider imports → Local call feeds** while the feed is in preview.
Check the last receipt, delays, unresolved costs, duplicates, rejections and
conflicts against a separate local manifest. Schedule a future UTC cutover.
Only one selected feed contributes at any instant, using attempt start time.
Earlier previews stay separate. The first partial day is visible in Calls.
The first full UTC day is eligible for reconciliation after its refresh delay.
Stop producers and drain the stream before stopping the writer. To switch
back, schedule the previous feed at a later time. Keep receipts, cutovers,
historical requests and all database migrations intact.

## 4. Optional passive SDKs

Use one reporter per server process. Keep the provider SDK and API base URL.
The following Python snippet works inside a synchronous handler. In an async
handler use the same `with` block and await the provider call.

```python
import os
from sdks.python.lws import Reporter, RESPONSES

reporter = Reporter(os.environ["LWS_COLLECTOR_ORIGIN"], os.environ["LWS_FEED_TOKEN"])
with reporter.attempt(RESPONSES, model, tags={"feature": "summary"}) as attempt:
    result = attempt.observe(client.responses.create(model=model, input=user_input))
```

For streams create the attempt with `stream=True`. Iterate over
`attempt.watch(stream)` or `attempt.watch_async(stream)`. For TypeScript on
a server runtime, import the reporter directly from the local source.

```ts
import { Reporter, RESPONSES } from "./sdks/typescript/lws.ts";

const reporter = new Reporter(process.env.LWS_COLLECTOR_ORIGIN!, process.env.LWS_FEED_TOKEN!);
const attempt = reporter.attempt(RESPONSES, model, {tags: {feature: "summary"}});
const result = await attempt.run(() => client.responses.create({model, input: userInput}));
```

For a stream use `{stream: true}` and `for await (const event of
attempt.watch(stream))`. Use `CHAT` for Chat Completions or `MESSAGES` for
Anthropic. For Chat streaming request the provider's final usage when
available. Initialize a new attempt for each visible retry or fallback.
A provider SDK may hide retries. Completed responses alone cannot verify
coverage. Use the local manifest and report the limitation to Finance.

Reporting is best effort. The SDK queues are in memory and bounded, with
three delivery attempts per event. Review `sent`, `rejected` and `dropped`
locally. Flush only at shutdown with `reporter.close(timeout=2)` in Python or
`await reporter.close(2000)` in TypeScript. Use `enabled=False` or
`{enabled:false}` to disable reporting independently of inference.
Never retry a provider call to recover missing telemetry.

## 5. Compare an immutable day

Each saved comparison ties a provider run and source selection to a specific
ledger revision, including unresolved attempts. **Reconcile → Revision history**
opens prior reports. **View saved calls** limits the request list to those
members. Newly received calls appear in live spend immediately. Refresh the
closed day to include them in a new comparison without fetching a second bill.
The previous comparison and any attached issue keep their original amounts.
Older installations can have legacy totals without membership evidence.

### Verify web calls and background jobs

Apply [migration 014](../db/migrations/014_coverage_checks.sql) with the
usual migration command and update the [importer and report grants](../README.md#inspect-a-billing-revision).
The local operator needs read access to the three receipt columns listed there
and read and insert access to `ledger_coverage_checks` to save checks. The
report role needs only read access to the new table. If access is missing,
Finance can still read the bill and sees that checks are unavailable.

Supply the importer’s `DATABASE_URL` through the local secret store. Substitute
the actual project, provider, billing scope and UTC start day for this example.

```sh
uv run --locked python -m lws.billing.recompare \
  local openai proj_pilot 2026-11-18 --manifest attempts.csv --record-coverage
```

Generate the manifest **outside** the reporter from a local application
outbox or equivalent independent source. Use one opaque 32-character lowercase
hex ID per actual provider attempt, including any visible retries. Pass the
same value as `attempt_id=...` to Python or `{attemptID: ...}` to TypeScript.
Both SDKs generate an ID when omitted. A malformed supplied ID increments
`rejected` and leaves inference alone. A request ID can group several attempts.
Include only a single scope, its selected feeds and the relevant UTC start day.

```csv
kind,attempt_id
web,11111111111111111111111111111111
job,22222222222222222222222222222222
```

Use 1 to 100,000 distinct IDs. Use `--manifest -` to read from standard
input. Keep the list local and out of support bundles. The check stores only
summary counts, a timestamp and a link to the frozen ledger. Rerunning the
same counts on that revision reuses its latest check. Omit `--record-coverage`
to inspect the counts without saving a check. Both commands can refresh the
ledger and comparison if late activity has arrived.

| Exit | Operator action |
| --- | --- |
| 0 | With a manifest, the IDs matched. Without one, the command only refreshed the day. |
| 1 | Investigate missing web calls, missing jobs, unexpected IDs or extra occurrences of an ID. With `--record-coverage` the finding is already saved. |
| 2 | Fix the input, scope, saved billing evidence, connection or grants. No check was saved. |

In **Reconciliation → Needs review**, open **Attempt mismatch** and choose
**Investigate coverage**. A missing $80 job can cancel an $80 overcharge.
The 2% dollar threshold and the share of recorded calls with a price cannot
detect that omission. The CSV carries the counts and check ID. Saved issues
keep the evidence shown when they were opened. Refresh a stale issue form
if a later check changed the counts.

A new ledger with late calls starts unverified. Rerun the command with the
complete independent list for that day. A price correction or reversal keeps
the same calls and can reuse the earlier check. A match is only as complete
as the independent source. Keep retries hidden by a provider SDK and any
untracked application paths in the pilot's list of limitations.

## 6. Preview and publish historical corrections

Enable the [issue workflow](../README.md) and a dedicated finance login.
From the project root, run the following as the migration owner in psql
against the intended self-hosted installation.

```sql
CREATE ROLE lws_finance LOGIN;
\password lws_finance
\i db/grants/finance.sql
```

Set `LWS_FINANCE_DATABASE_URL` on the private console and preview worker only.
Keep the database role inside trusted services. Individuals use the identity
proxy and workspace memberships. The dashboard login retains read access.
Use a persistent, issuer-qualified subject per person across all sessions.
Two IDs for one human would defeat separation of duties. Keep at least two
independently controlled admin identities available in strict mode.

1. In **Provider imports → Workspace settings · Correction approvals**, choose
   single-admin publication (initial default) or **Require two admins**.
   Enabling the stricter rule also upgrades outstanding drafts. Moving back
   requires another current workspace admin. Pending drafts retain the stricter
   rule. An admin can cancel a pending change. If an admin leaves, the customer's
   identity administrator replaces their membership. LWS support has no override.
2. Open a ready billing day, choose **Dispute price**, save the issue and
   select **Preview a corrected rate**. Enter the exact served model, tier,
   context, component, USD per million tokens, inclusive UTC period (1–31
   closed days), reason and a local reference. Every day needs a comparable
   ledger. Keep prompts, secrets, personal data and signed URLs out of notes.
3. Queue the preview. Run the following worker once or schedule repeated
   invocations. It claims queued work with `FOR UPDATE SKIP LOCKED` and reads
   up to 200 eligible attempts per batch. It reproduces original costs with
   the shared Go calculator and checks the saved price hash before repricing.

```sh
npm run build
LWS_REPLAY_BIN="$PWD/.local/bin/lws-replay" uv run --locked python -m lws.billing.corrections
```

4. Reopen the draft on the issue. Check the original and current bills, gap,
   customer and feature totals, changed and unresolved calls, price versions
   and line items. Zero-impact proposals cannot publish. The browser lists
   up to 500 groups and pages through calls in sets of 100. A failed job
   cannot publish. Correct its inputs and queue another preview.
5. Publish the reviewed digest, or submit it for another admin to approve.
   The server rechecks identity, role, policy, source, membership, revision
   and preview digest. Any overlapping proposal based on a superseded day
   needs a fresh review. Keep the same operation UUID on transport retries.
   A rejected draft needs a reason. Approval and the audit row commit with
   the new ledger revision. Current spend, affected calls and exports then
   reflect the change. The active forward price book, raw requests and budget
   settlements stay unchanged.
6. To undo a publication while it is current, queue a reversal, document
   why, run the worker and repeat the approval process. If intervening
   revisions have superseded it, review a fresh proposal against the current
   evidence. Never remove a ledger revision to roll back a price.

## 7. Explain and resolve a spending change

Use **Investigate** to compare two disjoint closed UTC windows. Filter by
provider, account, feature, team, environment and model. Open the calls behind
a contributor or export the exact pico-USD totals. An investigator can create
an issue, assign an owner and preserve the comparison, driver breakdown and
samples. A viewer can read permitted evidence. Corrections require an admin.

The breakdown applies volume at prior unit cost first, then changes in the
mix of providers, features, models, tiers and context. It values usage and
cache changes at prior observed rates where available. New cohorts count as
mix. The residual rate change uses effective component rates. Published
adjustments are shown separately. Fractional arithmetic rounds only at the
end. Missing evidence, an empty period, a mismatch or more than 2,000 cohort
rows suppresses the breakdown.

A low cache-read share can justify checking for reusable prefixes locally.
The feature owner should compare cost per comparable task, quality and latency
before recording a result and resolving the issue. No prompt, routing or
cache setting is changed. The pilot keeps alerts and diagnostic evidence local.
A correction or resolved issue alone establishes no savings.

## Local verification and open release checks

Use Go, Node 24, Python 3.13, uv, Chrome, Redis and PostgreSQL binaries on PATH.
The integration tests create temporary clusters and use only local fixtures.

```sh
npm ci --ignore-scripts
npm run build
go vet ./...
go test -race -mod=readonly ./cmd/collector ./cmd/replay
go test -count=1 -mod=readonly ./...
LWS_MODE=dev LWS_INTEGRATION=1 \
  LWS_GATEWAY_BIN="$PWD/.local/bin/lws-gateway" \
  LWS_COLLECTOR_BIN="$PWD/.local/bin/lws-collector" \
  uv run --locked --extra admin python -m unittest \
    lws.ledger.test_worker lws.billing.test_worker \
    lws.billing.test_cost_files lws.console.test_saas_unit sdks.python.test_lws -v
node --experimental-strip-types --test sdks/typescript/test_lws.mjs
./node_modules/.bin/tsc --strict --noEmit --target es2022 --module esnext --lib es2022,dom sdks/typescript/lws.ts
LWS_MODE=dev LWS_INTEGRATION=1 uv run --locked --extra admin python -m scripts.browser_finance
uv run --locked --extra admin python -m scripts.rehearse_pilot
uv run --locked --extra admin python -m scripts.replay_reporting
```

The callback rehearsal uses one disposable collector and a list of 500 web
and 500 background IDs at a target 100 calls per second. Compare the two
p99 measurements for the first chunk and for a complete result. The local
Python run recorded all 1,000 calls once within five minutes. No calls
were unpriced. The enabled and disabled p99 values were 0.2367 and 0.0534 ms
for complete results and 0.1739 and 0.0591 ms for the first chunk. These
timings measure Python callback overhead on local objects. They exclude
provider latency, SDK internals, production load and the gateway path.
In a separate burst, stopping the writer queued 128 reports and all 128
drained on restart. Terminating the collector mid-stream left the application
result intact. The SDK dropped one report after exhausting its retries.
Treat the interval as incomplete. Check local SDK counters as well as Redis
backlog. A collector cannot count a report that never arrived.

The synthetic replay, both billing-source orderings, failed pagination,
duplicate and conflicting delivery, crash recovery, SDK callbacks and
$950 dual-feed rehearsal have passed locally. Browser verification covered a
CSV preview, confirmation, cutover and provider-only view. Customer export
mapping, Finance sign-off, production-scale latency and delivery measurements,
a signed release and customer restore still require independent evidence.
The local browser rehearsal requires two distinct admins and checks the
published CSV and previous calls. It opens an issue for a missing job inside
the dollar threshold and checks that exported evidence omits manifest IDs.
The recovery tests restore both amounts, the reversal, policy history, issue
evidence, coverage counts and price versions to a separate database. See [operations](OPERATIONS.md) for installation and restore, and
the [pilot checklist](PILOT.md) for release acceptance.
