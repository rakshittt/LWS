# Hosted finance pilot on Vercel and Railway

Use an isolated deployment and empty database per customer. The browser talks only to the Vercel FastAPI app. The customer's application continues calling OpenAI or Anthropic directly. LWS never needs an inference key for this setup.

| Pilot capability | Services to enable |
| --- | --- |
| Start with customer-supplied billing CSVs | Vercel and Neon Postgres |
| Attribute individual calls and measure coverage | Add Railway collector and writer with a dedicated TLS Redis stream |
| Pull provider bills automatically | Add the appropriate Railway import job with a separate admin credential |
| Preview and publish corrections | Add the Railway preview job and the dashboard finance connection |

Only enable services the customer has agreed to use. Bill totals alone cannot identify individual calls. Passive reporting cannot stop inference, enforce budgets or guarantee delivery. The hosted services process financial metadata, opaque identifiers and user email addresses outside the customer's network. Never submit prompts, responses, raw logs, personal information in tags, or credentials in CSVs. For a local-only data boundary use the [self-hosted guide](FINANCIAL_ACCOUNTABILITY.md).

## 1. Prepare the database

Use an empty Neon project or database dedicated to this pilot. Keep the existing production data out of the pilot. Choose regions close to the customer and to one another. Set backups and retention before inviting anyone.

Use a trusted operator shell with a secret manager. Do not source a developer's `.env`, echo credentials, put passwords on command lines or run with shell tracing. Set `DATABASE_URL` and `DATABASE_URL_UNPOOLED` to the pilot migration owner's direct TLS connection. `LWS_MIGRATE_DATABASE_URL` takes precedence when present. Configure `PGSERVICE` or libpq environment variables for `psql` to reach that same database. Check the target and role first.

```sh
psql -X -c 'SELECT current_database(), current_user'
uv sync --locked --extra admin
uv run --locked python -m lws.ledger --migrate
```

Create ordinary LOGIN roles once as the owner. Set a different random password for each using `\password role_name` in `psql` or a secret manager. Do not grant ownership, role administration or membership in the owner role.

```sql
CREATE ROLE lws_auth LOGIN;
CREATE ROLE lws_report LOGIN;
CREATE ROLE lws_issue_writer LOGIN;
CREATE ROLE lws_billing LOGIN;
CREATE ROLE lws_writer LOGIN;
CREATE ROLE lws_importer LOGIN;
CREATE ROLE lws_finance LOGIN;
CREATE ROLE lws_collector LOGIN;
```

```sh
psql -X -v ON_ERROR_STOP=1 -f db/grants/hosted-pilot.sql \
  -f db/grants/finance.sql -f db/grants/pilot-partitions.sql
```

Reapply grants after migrations. Schedule `db/grants/pilot-partitions.sql` monthly from an owner-controlled maintenance job. It prepares UTC request partitions from 31 days ago through 62 days ahead. Alert on failure. Leave DDL access out of all deployed services. Remove the migration connection variables when finished.

## 2. Assign a workspace and users

Set `LWS_PILOT_SETUP_DATABASE_URL` only in the operator shell to a trusted direct setup connection. Replace the example IDs throughout. Confirm the provider scope belongs exclusively to this pilot. The first command maps one LWS project to one real provider project or workspace.

```sh
uv run --locked python -m lws.pilot setup acme project01 openai proj_REPLACE
# For Anthropic, use the actual workspace ID instead
# uv run --locked python -m lws.pilot setup acme project01 anthropic wrkspc_REPLACE
```

Generate a unique high-entropy `LWS_INVITE_CODE` per person in a password manager and inject it as an environment variable. Use 32 random bytes encoded as hex. The CLI accepts 32–128 URL-safe letters, digits, underscores or hyphens.

```sh
uv run --locked python -m lws.pilot invite acme project01 owner@example.com --role admin
unset LWS_INVITE_CODE
```

Deliver the code separately over a verified private channel. Invitations are email-bound, single use and valid for 48 hours. Only the digest is stored. Running the command again with a fresh code replaces a pending invitation for the same role and scope. Use `viewer` or `investigator` for narrower access. Before enabling two-person approval, invite and verify a second workspace `admin` with another email and code. Unset `LWS_PILOT_SETUP_DATABASE_URL` after provisioning.

## 3. Configure Vercel

Create a dedicated project without a Git auto-deployment connection. Use production environment variables only, separate from other pilots and previews. Use role-specific pooled TLS URLs to the pilot database.

| Variable | Value |
| --- | --- |
| `LWS_DASHBOARD_HOSTS` | Additional exact hostnames separated by commas, such as `finance.example.com,pilot.example.com`. Omit the scheme, port, path and wildcards. |
| `LWS_CONSOLE_BASE` | Canonical HTTPS origin for account emails |
| `LWS_SESSION_SECRET` | Stable random secret of at least 32 characters |
| `LWS_SAAS_DATABASE_URL` | `lws_auth` |
| `LWS_DASHBOARD_DATABASE_URL` | `lws_report` |
| `LWS_BILLING_DATABASE_URL` | `lws_billing` for CSV and feed administration |
| `LWS_COLLECTOR_ORIGIN` | Public HTTPS origin of the collector, without a trailing slash. Omit until the collector is running |
| `LWS_ISSUES_DATABASE_URL` | `lws_issue_writer` for issue management |
| `LWS_FINANCE_DATABASE_URL` | `lws_finance` when the preview job is running |
| `LWS_MAIL_DRIVER`, `LWS_MAIL_FROM`, `LWS_SMTP_URL` | `smtp`, verified sender and authenticated TLS SMTP URL for account recovery |
| `LWS_REDIS_URL` | Separate TLS Redis for shared login throttling. Without it the fallback is per process |

Keep [Vercel system environment variables](https://vercel.com/docs/environment-variables/system-environment-variables) enabled. LWS trusts the exact deployment (`VERCEL_URL`), production (`VERCEL_PROJECT_PRODUCTION_URL`) and branch (`VERCEL_BRANCH_URL`) hosts Vercel supplies. If you see **Invalid host header**, check the hostname in the address bar against those three values. Add any missing aliases to `LWS_DASHBOARD_HOSTS` for the affected environment and [redeploy](https://vercel.com/docs/environment-variables/managing-environment-variables). Pilot mode ignores wildcard hosts and `LWS_ALLOW_ANY_HOST`. Test `/healthz` on the stable domain as well as the generated URL.

Configure edge rate limits for authentication and restrict access while testing. Leave provider keys, setup access, migration DSNs, stream credentials and gateway keys off Vercel. The entrypoint forces pilot mode and secure cookies. The dashboard serves its own assets and APIs on the same origin. There is no separate frontend build or database migration during startup.

For a local package check with no deployment or production credentials, use Node 24, Python 3.13 and uv. Run from the repository root.

```sh
tools=$(mktemp -d)
npm install --prefix "$tools" --ignore-scripts --no-audit --no-fund vercel@69.10.0
VERCEL_CLI="$tools/node_modules/.bin/vercel" bash scripts/vercel_pilot.sh --check
```

The pinned Python builder in `vercel.json` overrides the project's default build settings. The script checks the function, routing, dependencies, dashboard assets and public files in a disposable staging directory.

For a release, protect the GitHub `hosted-pilot` environment with approval and tag restrictions. Add environment secret `VERCEL_TOKEN` and environment variables `VERCEL_ORG_ID` and `VERCEL_PROJECT_ID`. Set repository variable `LWS_DEPLOY_PILOT=true` only for an approved target. The [release workflow](../.github/workflows/release.yml) publishes a [prebuilt deployment](https://vercel.com/docs/cli/deploying-from-cli) after the signed image job succeeds on a release tag such as `v0.1.0`. It targets one Vercel project. Keep the switch off for unrelated releases. Do not use `vercel --prod` from a developer checkout.

## 4. Connect passive reporting

Skip this section for billing-only pilots. Provision a dedicated TLS Redis instance with TCP access and eviction disabled. Set `GW_REDIS_URL` to the `rediss://` connection in a trusted shell. Check the actual Redis plan before accepting traffic.

```sh
uv run --locked python -m lws.ledger.check_stream
```

This creates a short-lived random stream and exercises Lua, consumer groups, pending-message recovery, acknowledgement and deletion. A REST endpoint cannot replace the TCP URL. Stop here if the check fails.

Reopen the trusted setup connection in `LWS_PILOT_SETUP_DATABASE_URL`. Generate an independent random `LWS_FEED_TOKEN` per feed using the invitation secret format. Keep the original token only on the customer's application server after setup.

```sh
uv run --locked python -m lws.pilot feed acme project01 openai proj_REPLACE sdk01 --kind sdk
unset LWS_PILOT_SETUP_DATABASE_URL LWS_FEED_TOKEN GW_REDIS_URL
```

Store the returned JSON array in `LWS_FEEDS_JSON` on the collector only. It contains the binding and token digest. For multiple feeds combine the objects into one array. Use `--kind records` for an approved existing-record feed. Rotate by replacing the application credential and the collector digest together. Never send the raw token to a browser.

## 5. Configure Railway

Create an isolated environment and empty services with the exact names below. Create only the ones you plan to run. Use the signed worker image from the same release as the dashboard. Configure registry pull access for private GHCR images. Disable automatic source builds and sleeping for the collector and writer. Provision the following variables separately on each service.

| Service | Runtime | Variables |
| --- | --- | --- |
| `lws-collector` | Always on, HTTPS ingress only | `GW_REDIS_URL`, `LWS_RAILWAY_INGEST_HOST` set to the exact lowercase public hostname without scheme or port, and either `LWS_COLLECTOR_DATABASE_URL` for `lws_collector` or legacy `LWS_FEEDS_JSON` |
| `lws-writer` | Always on, private | Same `GW_REDIS_URL`, `DATABASE_URL` for `lws_writer` |
| `lws-openai` | Daily 03:15 UTC | `DATABASE_URL` for `lws_importer`, `LWS_BILLING_PROJECT_ID=project01`, `LWS_OPENAI_PROJECT_ID`, `OPENAI_ADMIN_KEY` |
| `lws-anthropic` | Daily 03:45 UTC | `DATABASE_URL` for `lws_importer`, `LWS_BILLING_PROJECT_ID=project01`, `LWS_ANTHROPIC_WORKSPACE_ID`, `ANTHROPIC_ADMIN_KEY` |
| `lws-preview` | Every 5 minutes | `LWS_FINANCE_DATABASE_URL` for `lws_finance` |

Use TLS database connections. Let Railway supply `PORT` and leave `LWS_COLLECTOR_ADDR` unset. Use a dedicated HTTPS domain for the collector, limit request rates at the edge and leave all other services without public domains. No provider credential belongs on the collector or writer. Each import job verifies the configured mapping before pulling the last seven closed UTC days. Keep the jobs disabled when using exports alone.

### If the collector exits immediately

1. Open **Variables** on the service that emitted the error, in the deployed environment. Railway's built-in variables do not include the LWS feed or Redis connection. A local `.env` does not configure the service.
2. In **Settings → Networking → Generate Domain**, assign an HTTPS domain to the collector. Set `LWS_RAILWAY_INGEST_HOST` to that exact hostname without `https://`, a port or a trailing slash. [Railway public networking](https://docs.railway.com/networking/public-networking)
3. Set `LWS_COLLECTOR_DATABASE_URL` to the `lws_collector` connection so console-created feeds authenticate from Postgres. Keep `LWS_FEEDS_JSON` only for a legacy collector that cannot read the database. Set `GW_REDIS_URL` to the tested TLS TCP connection. Never put the SDK token or a provider key in the feed configuration.
4. With those settings injected in a trusted shell, run `/app/bin/lws-collector --check-config` in the signed worker image, or `.local/bin/lws-collector --check-config` after a local build. For a local Railway simulation set `PORT=8080` for the check. The command validates inputs offline and exits. Keep the normal start command for deployment.
5. Apply the staged variables and check `/readyz`. A 503 there means the collector started but Redis did not answer its authenticated ping. Check TLS, credentials and networking. Confirm the writer uses the same dedicated stream and database mapping before sending customer events.

The collector ships with the release's default pricing YAML for Railway images missing the file. An invalid file or an explicit `GW_PRICE_BOOK` override that cannot be read still blocks startup.

### Stage the signed release

Use a trusted checkout of the approved tag. Download and extract its complete `lws-release` GitHub Actions artifact into `./release`. Install Cosign as in the release workflow. Authenticate to GHCR if needed and sign in to the target Railway account. Set `repo` to the GitHub owner/repository, `tag` to the approved release tag and `railway_project` to the Railway project ID.

```sh
railtools=$(mktemp -d)
npm install --prefix "$railtools" --no-audit --no-fund @railway/cli@5.91.2
export PATH="$railtools/node_modules/.bin:$PATH"
railway login
python3 scripts/stage_railway.py --release ./release --repo "$repo" --tag "$tag" \
  --project "$railway_project" --environment pilot lws-collector lws-writer lws-openai lws-preview
```

Adjust the service list to match the deployment. This command verifies the signed release files, image digests and SBOM attestations and performs a dry run. Repeat with `--stage` to submit only those settings for review. Inspect the staged image digest, command, health checks, restart policy, schedules, variables and domains against [services.json](railway/services.json). Apply the reviewed changes in Railway. See [Railway environment editing](https://docs.railway.com/cli/environment) and [cron jobs](https://docs.railway.com/cron-jobs).

## 6. Prove the deployment before sending customer data

Run the following with the two HTTPS origins set without trailing slashes. The collector checks only apply to passive reporting.

```sh
curl -sS -o /dev/null -w '%{http_code}\n' "$LWS_CONSOLE_BASE/healthz"   # 204
curl -sS -o /dev/null -w '%{http_code}\n' "$LWS_CONSOLE_BASE/readyz"    # 204
curl -sS -o /dev/null -w '%{http_code}\n' "$LWS_COLLECTOR_ORIGIN/readyz" # 200
curl -sS -o /dev/null -w '%{http_code}\n' -X POST \
  "$LWS_COLLECTOR_ORIGIN/v1/usage-events"                              # 401
```

1. Redeem a test invitation at `/signup`. Confirm reuse fails. Sign out and sign in at `/login`. Check that the assigned workspace is empty, other projects are denied and adding `?demo=1` cannot display sample data.
2. In **Provider imports**, preview a test CSV using the exact schema at `/docs`. Confirm the scope, UTC range and totals. Select CSV as primary for the intended effective date if using exports. The API is the default. When both exist, investigate differences without adding the two totals together.
3. For reporting, set `LWS_COLLECTOR_ORIGIN` on Vercel after the collector `/readyz` check passes. A workspace admin then creates a feed in `/console?view=sources` and copies the one-time token. Set `LWS_COLLECTOR_ORIGIN` and `LWS_FEED_TOKEN` on the application server. The token identifies the workspace and maps usage to that dashboard. Download the Python or TypeScript SDK from `/sdk/...`, or POST the HTTP examples at `/docs#languages`. Verify one controlled provider call reaches the preview once with the expected opaque tags and usage. Schedule one accounting feed for a future UTC day. The collector accepts usage events only. Never point an inference client's base URL at it.
4. Check the writer and job logs for successful completion without payloads or secrets. Reconcile after a full active UTC day, at least 24 hours after close and with sufficient provider freshness. Review missing attempts and unpriced usage separately from dollar differences. Test a correction with two admins, export the result and reopen the original pinned comparison.
5. Monitor queue depth, pending entries, SDK drops, stale imports, job failures, database limits and partition creation. A healthy endpoint alone does not establish accounting completeness. During an outage inference may succeed while metadata is lost. Treat lost reports as a coverage gap.

Local checks use disposable Postgres, Redis, Chrome and synthetic provider responses. With the tools from [verify.yml](../.github/workflows/verify.yml) installed, run these checks in a clean shell without live credentials.

```sh
npm ci --ignore-scripts --no-audit --no-fund
npm run build
export LWS_INTEGRATION=1 LWS_REPLAY_BIN="$PWD/.local/bin/lws-replay"
export LWS_COLLECTOR_BIN="$PWD/.local/bin/lws-collector"
LWS_MODE=pilot uv run --locked --extra admin python -m scripts.browser_hosted
LWS_MODE=pilot uv run --locked --extra admin python -m scripts.browser_finance
LWS_MODE=dev uv run --locked --extra admin python -m scripts.rehearse_pilot
LWS_MODE=dev uv run --locked --extra admin python -m scripts.replay_reporting
```

## Rollback

Pause new reports at the application, record the affected time interval, drain pending entries with the writer and suspend scheduled jobs. Disable further releases. Restore the previous compatible Vercel deployment and stage the matching signed Railway digest. Recheck role grants, migrations and readiness before resuming. Preserve the database, queue, comparisons and audit evidence. If schemas are incompatible, keep ingestion paused and roll forward with a reviewed fix. Reconcile any gap against an independent manifest or the provider bill.
