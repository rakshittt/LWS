# First-customer finance pilot

Use one dedicated OpenAI project or Anthropic workspace. The pilot is complete
when Finance signs off on a comparable day and resolves a real spend issue
in LWS, and Platform verifies the release, access, and delivery checks below.

For billing-only onboarding or an application that retains its official provider
client, use the [financial accountability pilot](FINANCIAL_ACCOUNTABILITY.md).

### Gateway-free acceptance

- Finance names the dedicated provider scope, expected first full UTC day,
  primary billing source and administrators. Confirm the API or locally
  mapped CSV against the customer's bill. A provisional day cannot pass.
- Platform checks access through the identity proxy, collector isolation,
  key rotation, local logs, counted job and web IDs and disablement during
  a stream. An invoice match alone cannot verify coverage.
- For direct reporting, Platform [records a coverage check](FINANCIAL_ACCOUNTABILITY.md#verify-web-calls-and-background-jobs)
  from independent web and job IDs. Finance compares the check ID and counts
  in the dashboard, CSV and saved issue. Recheck any late jobs on a new
  ledger revision. Keep the original evidence local. Mark billing-only days
  unverified for individual call coverage.
- Finance investigates a change and reviews one historical correction,
  independent approval, rejection and reversal with synthetic data before
  enabling publication. Compare issue evidence, CSV, prior and current reports.
- Operations verifies all release signatures and SBOMs and records a restore
  and rollback using the [runbook](OPERATIONS.md#private-reporting-profiles).
  Keep all evidence at the installation.

**Release decision — hold for customer use.** The native rehearsal and
browser workflow passed. Platform still owns the real container and cluster
drills, signed CI artifacts and production load measurements. Security owns
deployment-specific identity, egress and secret isolation checks. Customer
Finance owns export mapping, invoice comparison and approval. No customer
database or credentials are needed for the local rehearsal.

The following procedure covers the gateway deployment.

## Prepare the deployment

1. Record the LWS workspace and project, dedicated provider scope, gateway
   provider account alias, first comparable UTC day, and approved models.
   Ensure all traffic in that provider scope goes through the pilot gateway
   from that day onward. Use a provider key scoped to that project or workspace.
2. Configure the `console_billing_scopes` mapping and use the same account
   alias in the gateway and daily billing job. Add the customer's Finance
   investigator and viewer using issuer-qualified subjects from the identity
   proxy. Record a named owner for Platform support and one for Finance
   approval. Follow the [console setup](../README.md#start-the-dashboard)
   and [deployment instructions](OPERATIONS.md#install-and-configure).
3. Verify the signed gateway, worker, and console digests and their SPDX
   attestations. Record the CI run, Helm revision and storage class. Rehearse
   install, upgrade and restore with the pilot storage and identity
   configuration. Check the restored ledger, price evidence, billing revisions,
   and closed issue. [Release and recovery steps](OPERATIONS.md)
4. Sign in through the customer identity proxy. Verify a viewer can read a
   permitted issue and its export and receives a denial on writes. Try a
   request link, issue link, and export while signed in without access to
   that project. Verify access is denied and a client-supplied identity header
   grants no access.

## Verify traffic and ledger delivery

Use a fresh virtual key ID for each measured run. Use an isolated gateway
deployment or pause other traffic so the forwarded counters cover exactly
this key, project, provider, and account. Keep the production budget policy
enabled. Record the offered rate, duration, JSON/SSE mix, request sizes,
gateway and Redis configuration, and errors.

- Take per-replica snapshots of `lws_gateway_forward_started_total`,
  `lws_gateway_forward_finished_total`, `lws_gateway_delivery_dropped_total`,
  and `lws_gateway_budget_unavailable_total`. Take the first before submission
  and the second after all calls drain. Use the exact sum of finished deltas
  as the denominator. Confirm started and finished deltas agree. Repeat the
  measurement if a counter resets, a replica is replaced, or either snapshot
  is incomplete.
- Send traffic with known customer, feature, and environment tags. Verify
  presence for those values in **Investigate**. Include one intentionally
  untagged call to verify it appears as **Unattributed**. Inspect cached input
  and reasoning usage where available. Reproduce a charge from the provider
  usage, applied rates, and stored price-book hash.
- Measure direct and proxied p99 using the same workload and upstream.
  Compare JSON completion and SSE time to first body byte separately.
  Both overheads must be below 10 ms and the latency replay must succeed
  without request errors. The local harness defaults to 1,000 scheduled
  RPS. `LWS_LATENCY_RPS` lets operators rehearse an agreed lower pilot
  load and report it separately. [Local harness](../README.md#verification-by-increment)
- Record UTC start before sending the first request and UTC end after draining.
  After five more minutes, run the ledger check with the read-only report
  connection supplied through the environment:

  ```sh
  uv run --locked python -m lws.ledger.pilot_check \
    --provider "$PILOT_PROVIDER" --project "$PILOT_PROJECT" \
    --account "$PILOT_ACCOUNT" --key-id "$PILOT_KEY_ID" \
    --start "$PILOT_START_UTC" --end "$PILOT_END_UTC" --forwarded "$PILOT_FORWARDED"
  ```

  Save the JSON with the counter snapshots. The check requires delivery within
  five minutes for at least 99.9% of forwarded attempts and reports counts for
  unpriced, missing usage and unattributed traffic. A delivery pass still
  requires Finance to review pricing and attribution coverage. Investigate
  drops, fail-closed rejections and backlog before signing off. Exercise
  saturation and recovery on the isolated deployment.

## Resolve a real spend issue

1. Confirm the daily billing job ran for the dedicated scope. In
   **Reconciliation**, select a full UTC day and wait until its comparison is
   ready. Save the run link, provider and ledger totals, and signed difference.
   For a gap, trace unpriced or missing usage, unattributed spend, timing,
   or scope differences and record the evidence for the likely cause.
2. Create an issue from a real **Reconciliation** gap or from a real change
   in **Investigate**. Drill into the contributing customers, features,
   environments and requests. Assign the issue to an investigator with
   project access. Record what changed, the action taken, what the
   investigator verified, and the resolution.
3. Open the saved evidence after the next refresh. Verify it still links to
   the original request or billing revision. Export the issue through the
   authorized console and confirm the history includes assignment and
   resolution.
4. Record approval from the named Finance and Platform owners with links to
   the evidence. For each unresolved finding, record the owner, priority,
   observed impact, and what would verify a fix.
