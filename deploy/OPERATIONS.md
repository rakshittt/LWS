# Operate LWS on Kubernetes

The chart deploys the gateway, ledger writer, console, schema job, and optional
provider billing jobs. Use operator-managed Postgres, Redis, and an identity
proxy. Keep the chart services private and terminate TLS at the proxy. The
release workflow targets Linux amd64. The gateway uses a persistent spool claim
per replica and follows the configured budget failure policy when Redis or
the writer is unavailable.

For the gateway-free pilot, use the [private reporting profiles](#private-reporting-profiles)
and the [finance runbook](FINANCIAL_ACCOUNTABILITY.md).

## Verify a release

The tag-triggered GitHub Actions workflow runs verification, publishes the
gateway, worker, and console images by digest, signs each digest, and attaches
a signed SPDX SBOM. The `lws-release` artifact contains the Helm package,
the signed image values, two signed SDK source archives, two signed deployment profiles and three SPDX files. The verification workflow
uses unpublished fixture images for the Kind drill. [Cosign verification](https://docs.sigstore.dev/cosign/verifying/verify/) · [BuildKit SBOM attestations](https://docs.docker.com/build/metadata/attestations/sbom/)

Use the verifier from a trusted checkout, with the approved repository and
tag supplied independently. The image digest requirement in Helm alone does
not verify signatures. Stop installation on any failed check. Never enable
`development.allowUnpinnedImages` outside isolated testing.

```sh
bash scripts/verify-release.sh ./release "$LWS_RELEASE_REPO" "$LWS_RELEASE_REF"
```

Set `LWS_RELEASE_REF` to the exact release tag, `LWS_RELEASE_REPO` to its
GitHub `owner/repo`, and `LWS_IMAGE` to one of the digest references in
`release-values.yaml`. Repeat for all three images.

```sh
cosign verify "$LWS_IMAGE" \
  --certificate-identity "https://github.com/$LWS_RELEASE_REPO/.github/workflows/release.yml@refs/tags/$LWS_RELEASE_REF" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
cosign verify-attestation "$LWS_IMAGE" --type spdxjson \
  --certificate-identity "https://github.com/$LWS_RELEASE_REPO/.github/workflows/release.yml@refs/tags/$LWS_RELEASE_REF" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

## Install and configure

Create the namespace, provision both data services, and create the Secrets
before installing. Put DSNs, provider keys, and identity tokens in the Secret
store. Use distinct Secrets for the following deployments and jobs.

| Secret | Environment keys |
| --- | --- |
| Gateway | `GW_REDIS_URL`, `GW_API_KEY` or `GW_KEYS_JSON`, `OPENAI_API_KEY` and/or `ANTHROPIC_API_KEY`, compatible route keys as needed, optional `GW_METRICS_TOKEN`, `GW_TAG_HMAC_KEY` and `GW_LOOP_HMAC_KEY` |
| Writer | `DATABASE_URL`, `GW_REDIS_URL` |
| Console | `LWS_DASHBOARD_DATABASE_URL`, `LWS_DASHBOARD_PROXY_TOKEN`, optional `LWS_ISSUES_DATABASE_URL` |
| Migrator | `DATABASE_URL` with schema migration privileges |
| OpenAI billing job | `DATABASE_URL`, `LWS_OPENAI_PROJECT_ID`, `OPENAI_ADMIN_KEY` |
| Anthropic billing job | `DATABASE_URL`, `LWS_ANTHROPIC_WORKSPACE_ID`, `ANTHROPIC_ADMIN_KEY` |

Use TLS DSNs where supported and grant each Postgres login its own privileges.
The writer writes ledger rows and creates UTC request partitions as needed.
Provision ownership of the request partition parent and safe schema creation
rights for that login, or precreate the partitions with the schema owner.
Use the report, issue, and importer grants from the [README](../README.md).
The gateway and writer must point to the same Redis database. Configure
persistence and the `noeviction` policy for Redis budget and delivery state.

Example `site-values.yaml` uses precreated Secret names. Set the gateway spool
storage class to a class that can provision a writable claim for each replica.

```yaml
gateway:
  existingSecret: lws-gateway-env
  openaiAccount: pilot-openai
writer:
  existingSecret: lws-writer-env
console:
  existingSecret: lws-console-env
  allowedHosts: [console.example.com]
migration:
  existingSecret: lws-migration-env
billing:
  openai:
    enabled: true
    existingSecret: lws-openai-billing-env
    ledgerAccount: pilot-openai
    ledgerSince: "2026-01-01" # Replace with the pilot's first comparable UTC day.
```

```sh
helm upgrade --install lws ./lws-VERSION.tgz --namespace lws \
  -f release-values.yaml -f site-values.yaml --wait --timeout 10m
```

Configure the identity proxy to authenticate console traffic, remove any
client-supplied `X-LWS-Subject` and `X-LWS-Proxy-Token`, and set both headers
on the internal hop. Keep those headers out of access logs. To start in
provider-import-only mode, set `gateway.enabled=false` and `writer.enabled=false`
and configure a billing job without a ledger account or start date.

## Private reporting profiles

Install one profile per release. Use a fresh installation for the first pilot.
Keep service credentials in separate pre-existing Secrets. Apply the console,
issue, importer, billing and [finance grants](../db/grants/finance.sql) after
the migration job. Confirm DNS and a private HTTPS identity proxy before
enabling human access. Expose only the proxy to authenticated users.

| Profile | Services and configuration |
| --- | --- |
| `billing-only.yaml` | Migration and console. Add optional scheduled API jobs with dedicated read-only billing credentials. Enable a dedicated `LWS_BILLING_DATABASE_URL` to choose sources and preview or confirm files. Redis is unnecessary. |
| `direct.yaml` | Adds Redis, a private collector and a v2-only writer. The writer Secret supplies `DATABASE_URL` and `GW_REDIS_URL`. The collector Secret supplies `GW_REDIS_URL` and `LWS_FEEDS_JSON` only. No provider credential belongs in either. |
| Optional corrections | Add `LWS_FINANCE_DATABASE_URL` to the private console and a separate preview Secret. Set `corrections.enabled=true` and `corrections.existingSecret`. The job runs once a minute by default. It can calculate previews without accepting approval requests. |

The following example supplies Secret names for direct reporting. Choose
`billing-only.yaml` for import-only access. Configure site-specific billing
jobs, allowed hosts and storage separately. Pass the profile last so an older
site file cannot enable a gateway or the v1 writer.

```sh
helm upgrade --install lws "./release/lws-${LWS_RELEASE_REF#v}.tgz" --namespace lws \
  -f release/release-values.yaml -f site-values.yaml -f release/direct.yaml \
  --set migration.existingSecret=lws-migrate,console.existingSecret=lws-console \
  --set writer.existingSecret=lws-writer,reporting.existingSecret=lws-collector \
  --set corrections.enabled=true,corrections.existingSecret=lws-preview \
  --wait --timeout 10m
```

The collector requires a private IPv4 pod address. The chart creates a
ClusterIP on port 8091. Its ingress policy requires a policy-enforcing CNI
and a same-namespace client carrying `lws.local/report-to: lws` (replace
the value with the release name). Terminate TLS at a customer-managed
private proxy and protect the internal hop with the site's transport
controls. Only label the approved forwarding pods. The SDK accepts HTTPS
or loopback HTTP. No public ingress or cross-namespace grant is included.
Keep billing API credentials in the corresponding importer job only.

### Rehearsal without live services

With local dependencies installed, run `npm run build` and then
`uv run --locked --extra admin python -m scripts.rehearse_pilot`. This starts
disposable loopback services with a fake identity, local provider and empty
database. It checks both providers' CSV imports and duplicate confirmations,
then exercises direct delivery, a duplicate attempt and disabled reporting.
It also checks a closed day using independent web and job IDs. A delayed
job must clear the mismatch on a new ledger while leaving the earlier
comparison readable.
The browser and load commands are in the [finance guide](FINANCIAL_ACCOUNTABILITY.md).

Alternatively, run the following with Docker Compose. The test-only
identity proxy signs everyone in as a synthetic administrator. Never use
this setup with customer data. It uses an internal network and an ephemeral
database. The Compose project is separate from normal development.

```sh
docker compose --env-file /dev/null -f deploy/compose/compose.pilot.yaml --profile direct up --build -d
docker compose --env-file /dev/null -f deploy/compose/compose.pilot.yaml --profile direct exec -T identity python /fixture/check.py direct
```

Open `http://127.0.0.1:18090/console` locally. Tear down the disposable
project with `docker compose --env-file /dev/null -f deploy/compose/compose.pilot.yaml --profile direct down`.
To repeat the import-only rehearsal, substitute `billing-only` in both the
profile argument and the check command and start with a fresh project.
CI runs both profiles with unpublished images and exercises upgrades through
the Kubernetes Services in the disposable Kind cluster.

### Disable reporting and recover

1. Disable application reporting, keep the original provider client active
   and verify a normal response. Check reporter drops and flush the remaining
   in-memory queue. Leave the collector and writer running during the drain.
2. Check `XLEN lws:usage:v2` and pending consumers until the backlog is empty.
   [Compare local web and job IDs](FINANCIAL_ACCOUNTABILITY.md#verify-web-calls-and-background-jobs)
   to the frozen day. Use `--record-coverage` to make any gaps visible to Finance.
   Suspend previews and billing jobs, and remove the finance connection from
   the console to pause publication. Preserve the audit and source records.
3. Once drained, deploy the billing-only profile. Keep the database and
   price books. Roll back only to readers that understand all published
   revisions. Otherwise serve a verified report read-only during recovery.
4. Restore the backup into a separate database with scheduled jobs disabled.
   Reapply roles and grants. Check base request charges and price hashes,
   `ledger_members`, `ledger_comparisons` and `ledger_coverage_checks` by day,
   all provider revisions,
   issue history and evidence, policy decisions in `finance_events` and the
   latest `accounting_requests` total. Compare the active dashboard, a
   pinned earlier report and CSV before authorizing cutover. Retain the old
   database untouched until the customer approves the switch.

## Upgrade and rollback

1. Record current image digests and Helm revision. Take a Postgres backup and
   verify its restore in a separate database. Retain the gateway spool claims.
   The gateway now buffers attempts in `/var/lib/lws/spool/private` with mode
   `0700`. When switching between this chart and one that used the volume root,
   pause traffic and let each old gateway drain its spool before changing paths.
   If any `attempt-*.json` files remain, recover them with the original gateway
   before proceeding. The new path does not replay files from the old path.
2. Before a schema upgrade, suspend existing billing jobs and let active imports
   finish. Set `billing.openai.suspend` or `billing.anthropic.suspend` in the
   upgrade values for each enabled job.
3. Apply the chart and pinned, signed image references. The Helm pre-install and pre-upgrade
   hook runs migrations before rolling out the app. Failed migration jobs remain
   available for diagnostics. Migration SQL runs in one transaction. [Helm chart hooks](https://helm.sh/docs/topics/charts_hooks/)
4. Verify the gateway and console are ready, the writer resumes its heartbeat,
   and the first post-upgrade call appears with charge evidence. Resume billing
   jobs using the upgraded image. Verify an older import and its issue link.

For a rollout failure, inspect `kubectl -n lws get pods,jobs,pvc` and the
migration job logs before retrying. Use `helm rollback lws REVISION --namespace
lws --wait` with a previous app revision compatible with the installed database
schema. Helm rollback applies workload manifests. Database recovery uses the
verified backup and a separately provisioned restore target.

## SaaS mode (BYOK Cloud)

**Official data plane:** Neon Postgres + Upstash Redis.

| Secret / env | Source |
|--------------|--------|
| `DATABASE_URL` | Neon **pooled** URL (`…-pooler…`, `sslmode=require`) for gateway, writer, admin |
| `LWS_MIGRATE_DATABASE_URL` | Neon **direct** URL (no `-pooler`) for `lws.ledger --migrate` |
| `GW_REDIS_URL` | Upstash Redis URL with TLS (`rediss://default:…@….upstash.io:6379`) — not the REST API |
| `LWS_CREDENTIALS_KEY` / `LWS_SESSION_SECRET` | Operator-generated secrets |

Compose against managed services: `docker compose --project-directory . -f deploy/compose/compose.saas.cloud.yaml up -d --build`.
Local Compose Postgres/Redis remains available via `deploy/compose/compose.yaml` + `deploy/compose/compose.saas.yaml`.

Set Helm `mode: saas` and supply gateway/console secrets with the same variables.
Console also accepts `LWS_PUBLIC_API_BASE`, `LWS_COOKIE_SECURE`, and
`LWS_MAIL_DRIVER`. The `console` driver suppresses delivery and redacts links. Configure `smtp` with `LWS_SMTP_URL` for account verification and password reset.
Put Caddy/nginx in front with HSTS, for example:

```
api.example.com {
  encode gzip
  reverse_proxy gateway:8080
  header Strict-Transport-Security "max-age=31536000; includeSubDomains"
}
console.example.com {
  encode gzip
  reverse_proxy console:8090
  header Strict-Transport-Security "max-age=31536000; includeSubDomains"
}
```

Compose equivalent: `deploy/compose/compose.yaml` + `deploy/compose/compose.saas.yaml` (optional
`--profile billing` for reconciliation one-shots).

## Readiness and alerts

- Gateway `/healthz` is liveness. `/readyz` pings Postgres (when BYOK is
  configured) and Redis (when `GW_REDIS_URL` is set). Check authenticated Redis
  stream metrics for degraded ledger delivery.
- Console `/healthz` reports process availability. `/readyz` verifies database
  connectivity (`SELECT 1`).
- The writer's readiness probe checks its local heartbeat, refreshed after
  Redis and Postgres both respond. A dependency outage makes it unready while
  it retries. The gateway's per-budget fail-closed option remains available.
- Enable `monitoring.serviceMonitor.enabled` and
  `monitoring.prometheusRule.enabled` if Prometheus Operator is installed. Add
  discovery labels required by the local Prometheus instance. The monitor reads
  `GW_METRICS_TOKEN` from the gateway Secret. Billing job alerts use
  kube-state-metrics. Route the rules via the existing Alertmanager Slack or
  email receivers. Each enabled billing job runs in UTC with overlapping runs
  forbidden.

Check observed drops, backlog age, Redis availability, and fail-closed budget
rejections during incidents.
When checking shared Redis stream metrics, aggregate by max across gateway
replicas. Investigate slow delivery in the writer logs and check free space on
each spool claim. For a failed billing import, inspect the run status, fix the
scope or permission error, and rerun the scoped import through the worker.

Use the [pilot runbook](PILOT.md) to measure p99 overhead and ledger delivery
under the agreed traffic and streaming mix. The release targets are p99 below
10 ms and at least 99.9% of forwarded attempts stored within five minutes.

## Back up and restore

Use a dedicated Postgres backup service configuration and an encrypted backup
destination. For a consistent recovery point across Postgres, Redis, and the
gateway spool, coordinate a maintenance window, pause new traffic and billing
imports, and drain delivery before taking storage snapshots. Preserve Redis
persistence and spool claims through routine upgrades. Record the active image
digests, schema revision, pricing files, and backup timestamps. Manage identity
proxy configuration and Kubernetes Secrets with the deployment's secret store.

```sh
pg_dump --format=custom --file=lws.dump 'service=lws-backup'
pg_restore --exit-on-error --no-owner --no-privileges \
  --dbname='service=lws-restore' lws.dump
```

Point `lws-restore` at an empty, isolated database. Reapply scoped login grants
and operator-managed ownerships. Verify a request and its price version, a
billing revision, and a resolved issue with its history in the restored
console. Validate request counts and exact cost sums against the backup source.
Restore Redis from the corresponding storage snapshot when recovering queues
and budget counters. Verify budget state and writer catch-up before switching
traffic. Preserve the failed deployment's datastore and spool for investigation
until the recovery point has been accepted.

## Rehearse the deployment

The disposable Kind CI job runs [the Kubernetes smoke drill](../scripts/kubernetes-smoke.sh)
with a synthetic provider. It installs and upgrades the chart, exercises
Postgres and Redis outages, and checks a restored ledger. The Python integration
suite separately verifies upgrading legacy billing rows and restoring the
ledger, prices, billing revisions, and issue history in Postgres. Rehearse with
the pilot's actual storage class and identity proxy before the release gate.
