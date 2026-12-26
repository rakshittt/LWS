function issueEndpoint(settings, suffix = "") {
  const query = new URLSearchParams({workspace: settings.workspace, project: settings.project});
  if (settings.demo) query.set("demo", "1");
  if (!settings.issue) {
    if (settings.issueStatus) query.set("status", settings.issueStatus);
    if (settings.issueAfter) query.set("after", settings.issueAfter);
  }
  const path = settings.issue ? "/" + encodeURIComponent(settings.issue) : "";
  return `/api/issues${path}${suffix}?${query}`;
}

function issueHref(settings) {
  return "?" + esc(params({...state, view: "issues", ...settings}));
}

function renderIssueInbox() {
  const filters = ["all", "open", "resolved"].map((status) => `<a class="tab" href="${issueHref({issueStatus: status, issueAfter: ""})}"
    ${state.issueStatus === status ? 'aria-current="page"' : ""}>${status === "all" ? "All issues" : titleCase(status)}</a>`).join("");
  const rows = snapshot.issues.map((row) => `<tr><td><a class="row-key" href="${issueHref({issue: row.id})}">${esc(row.title)}</a>
    <span class="cell-note">${titleCase(row.kind)}</span></td><td>${badge(titleCase(row.status), row.status === "resolved" ? "good" : "warn")}</td>
    <td>${esc(row.owner_subject || "Unassigned")}</td><td>${utcDateTime(row.updated_at)}</td></tr>`).join("");
  const navigation = `<div class="request-pages">
    ${state.issueAfter ? `<a class="button subtle" href="${issueHref({issueAfter: ""})}">First page</a>` : ""}
    ${snapshot.next_page ? `<a class="button" href="${issueHref({issueAfter: snapshot.next_page})}">Next page</a>` : ""}</div>`;
  return `<section class="panel table-panel">${panelHead("Issue inbox", esc(snapshot.scope.project_name))}
    <nav aria-label="Issue status" class="filter-line tabs">${filters}</nav>
    ${rows ? table([["Issue"], ["Status"], ["Owner"], ["Updated"]], rows)
      : empty("No issues in this view", "Open an issue from a spend comparison or a flagged billing day.",
        '<a class="button" href="?view=investigate" data-view="investigate">Investigate spend</a>', "search")}
    ${snapshot.next_page || state.issueAfter ? navigation : ""}</section>`;
}

function savedRequestSample(sample, label) {
  return `<details class="issue-sample"><summary>${label} requests · ${number(sample.requests.length)} of ${number(sample.totals.requests)}</summary>
    ${sample.requests.length ? table([["Request ID"], ["Price version"], ["Cost", true]], sample.requests.map((row) => {
      const day = new Date(row.started_at).toISOString().slice(0, 10);
      const link = params({...state, view: "requests", q: "", after: "", attempt: row.attempt_id, provider: row.provider,
        start: day, end: day, ledger_revision: row.ledger_revision || "", ...Object.fromEntries(Object.keys(filterLabels).map(k => [k, ""]))});
      return `<tr><td><a class="row-key" href="?${esc(link)}">${esc(row.request_id)}</a><span class="cell-note">${utcDateTime(row.started_at)}</span></td>
        <td>${esc(row.price_version)}</td><td class="align-number">${picoToUsd(row.cost_pico_usd)}</td></tr>`;
    }).join("")) : "<p>No requests in this window.</p>"}</details>`;
}

function renderSavedEvidence(evidence) {
  const saved = evidence.snapshot;
  const rows = [["Captured at", utcDateTime(evidence.captured_at)], ["Snapshot SHA-256", `<span class="monospace">${esc(evidence.sha256)}</span>`]];
  let samples = "";
  if (evidence.kind === "billing_gap") {
    const day = saved.billing_day;
    rows.unshift(["Finding", esc(titleCase(saved.finding || "gap"))], ["Ledger revision", esc(day.ledger_revision || "—")],
      ["CSV minus API", exactUsd(day.source_difference_usd)], ["UTC billing day", fullDay(day.day_utc)], ["Provider scope", `${esc(providerLabel(day.provider))} · ${esc(day.scope_id)}`],
      ["Provider cost", exactUsd(day.amount_usd)], ["LWS cost", exactUsd(day.ledger_usd)],
      ["Difference", exactUsd(day.difference_usd)], ["Cost basis", billingCostBasis(day.cost_basis)],
      ["Unattributed LWS spend", exactUsd(day.ledger_unattributed_usd)],
      ["Import run", esc(day.run_id)], ["Last import", utcDateTime(day.fetched_at)],
      ["Provider watermark", utcDateTime(day.data_refreshed_at)]);
    const counts = Object.entries(day.attempts_by_cost_status || {});
    if (counts.length) rows.push(["Request coverage", counts.map(([status, count]) => `${number(count)} ${esc(titleCase(status).toLowerCase())}`).join(" · ")]);
    samples = coverageDetails(day);
    if (day.import_start_utc) samples += `<a class="button" href="${billingRevisionHref(day)}">View billing revision</a>`;
  } else {
    const {previous, current, delta} = saved.selected_totals;
    const {windows} = saved.comparison;
    const filters = Object.entries(saved.request_filters.tags).filter(([, value]) => value)
      .map(([key, value]) => `${filterLabels[key] || titleCase(key)} ${value}`);
    rows.unshift(["Contributor", esc(saved.selected_contributor || "Selected scope")],
      ["Filters", esc([providerLabel(saved.request_filters.provider), ...filters].join(" · "))],
      ["Previous window", `${fullDay(windows.previous_start)} – ${fullDay(windows.previous_end)} UTC`],
      ["Current window", `${fullDay(windows.current_start)} – ${fullDay(windows.current_end)} UTC`],
      ["Previous priced spend", `${picoToUsd(previous.cost)} · ${coverage(previous)}`],
      ["Current priced spend", `${picoToUsd(current.cost)} · ${coverage(current)}`],
      ["Change", picoToUsd(delta)], ["Current unattributed spend", picoToUsd(current.unattributed)]);
    if (saved.comparison.drivers_pico_usd) {
      for (const [factor, change] of Object.entries(saved.comparison.drivers_pico_usd)) {
        rows.push(["Whole comparison · " + titleCase(factor), picoToUsd(change)]);
      }
    }
    samples = savedRequestSample(saved.request_samples.previous, "Previous window") + savedRequestSample(saved.request_samples.current, "Current window");
  }
  return `<section class="panel issue-panel">${panelHead("Saved evidence", titleCase(evidence.kind))}
    <div class="detail-body">${details(rows)}${samples}</div></section>`;
}

function renderIssueDetails() {
  const issue = snapshot.issue;
  const actions = snapshot.can_write ? `<div class="detail-body issue-editor">
    <form class="issue-form" data-issue-assignment><label>Owner<select name="owner">
      <option value="">Unassigned</option>${snapshot.owners.map((owner) => `<option value="${esc(owner)}"
        ${owner === issue.owner_subject ? "selected" : ""}>${esc(owner)}</option>`).join("")}</select></label>
      <button class="button" type="submit">Save assignment</button><p class="issue-error" role="alert" hidden></p></form>
    <form class="issue-form" data-issue-note><label>Note or reason<textarea name="note" rows="3" maxlength="2000" required></textarea></label>
      <div class="issue-actions"><button class="button" type="submit" value="note">Add note</button>
      ${issue.status === "open" ? '<button class="button primary" type="submit" value="resolve">Resolve issue</button>'
        : '<button class="button primary" type="submit" value="reopen">Reopen issue</button>'}</div><p class="issue-error" role="alert" hidden></p></form></div>` : "";
  const timeline = snapshot.history.map((event) => {
    const detail = event.kind === "assigned" ? `${event.detail.from || "Unassigned"} → ${event.detail.to || "Unassigned"}` : event.detail.note;
    return `<li><div><strong>${titleCase(event.kind)}</strong><time datetime="${esc(event.happened_at)}">${utcDateTime(event.happened_at)}</time></div>
      <span>${esc(event.actor)}</span>${detail ? `<p>${esc(detail)}</p>` : ""}</li>`;
  }).join("");
  const exportLink = snapshot.can_export ? `<a class="button" href="${esc(issueEndpoint(state, "/export"))}">${icon("download", 14)} Export evidence</a>` : "";
  return `<div class="issue-toolbar"><a class="button subtle" href="${issueHref({issue: ""})}">Back to inbox</a>${exportLink}</div>
    <div class="split issue-split"><div><section class="panel issue-panel issue-state">${panelHead(esc(issue.title), esc(snapshot.scope.project_name))}
      <div class="detail-body">${badge(titleCase(issue.status), issue.status === "resolved" ? "good" : "warn")}
      ${details([["Owner", esc(issue.owner_subject || "Unassigned")], ["Opened by", esc(issue.created_by)],
        ["Revision", number(issue.version)], ["Updated", utcDateTime(issue.updated_at)]])}</div>
      <p class="detail-body">The owner can test one change locally on comparable work. Record cost, quality and latency in a note. Resolving an issue or correcting a price does not establish savings.</p>
      ${actions}</section>
      ${renderSavedEvidence(snapshot.evidence)}${correctionPanel()}</div>
      <section class="panel issue-panel">${panelHead("Activity", "Changes recorded in order")}<ol class="issue-timeline">${timeline}</ol></section></div>`;
}

function renderIssues() {
  return snapshot.issue ? renderIssueDetails() : renderIssueInbox();
}

let issueDraft = null;
const pendingIssueActions = new Map();

function openIssueForm(button) {
  if (!snapshot?.permissions?.issue_write) return;
  let source, title, caption;
  if (button.dataset.createIssue === "billing_gap") {
    const pinned = state.view === "billing";
    const row = pinned ? snapshot.selected_revision : visibleReports.find((report) => reportKey(report) === selectedReport);
    if (!row) return;
    const finding = button.dataset.finding || "gap";
    source = {kind: "billing_gap", finding, provider: row.provider, scope_id: row.scope_id, day: row.day_utc,
      run_id: row.run_id, pinned, comparison_id: row.comparison_id, coverage_check_id: row.coverage_check?.id, api_run_id: row.api_run_id, csv_run_id: row.csv_run_id};
    title = `${providerLabel(row.provider)} · ${button.textContent} · ${row.day_utc}`;
    caption = finding === "coverage" && row.coverage_status === "mismatch"
      ? `${row.scope_id} · Check ${row.coverage_check.id} · ${coverageFindings(row.coverage_check).join(" · ")}`
      : `${row.scope_id} · Import ${row.run_id} · ${exactUsd(row.difference_usd)} difference`;
  } else {
    const compare = snapshot.comparison;
    const row = [compare.total, ...compare.groups][Number(button.dataset.issueIndex)];
    if (!row || !compare.fingerprint) return;
    source = {kind: "spend_comparison", provider: state.provider, dimension: compare.dimension,
      current_end: compare.windows.current_end, previous_end: compare.windows.previous_end,
      window_days: Number(state.window_days || 7), fingerprint: compare.fingerprint, contributor: row.label,
      ...Object.fromEntries(Object.keys(filterLabels).map((key) => [key, state[key]]))};
    title = `${row.label || state.feature || "Scoped spend"} · ${BigInt(row.delta) < 0n ? "spend decrease" : "spend review"}`;
    caption = `${picoToUsd(row.previous.cost)} to ${picoToUsd(row.current.cost)} · ${compare.windows.current_start} to ${compare.windows.current_end} UTC`;
  }
  issueDraft = {source, scope: {workspace: snapshot.scope.workspace_id, project: snapshot.scope.project_id}};
  $("issue-title").value = title.slice(0, 160);
  $("issue-source-caption").textContent = caption;
  $("create-issue-error").hidden = true;
  $("create-issue-dialog").showModal();
  $("issue-title").focus();
}

async function saveIssueAction(form, endpoint, body, onSuccess) {
  const serialized = JSON.stringify(body);
  const signature = endpoint + "\n" + serialized;
  if (!pendingIssueActions.has(signature)) pendingIssueActions.set(signature, crypto.randomUUID());
  const key = pendingIssueActions.get(signature);
  const buttons = [...form.querySelectorAll("button")];
  const error = form.querySelector('[role="alert"]');
  buttons.forEach((button) => { button.disabled = true; });
  error.hidden = true;
  try {
    const response = await fetch(endpoint, {method: "POST", cache: "no-store", body: serialized,
      headers: {...csrfHeaders(), "Content-Type": "application/json", "Idempotency-Key": key}});
    const result = await response.json();
    if (!response.ok) {
      if (response.status < 500) pendingIssueActions.delete(signature);
      throw new Error(typeof result.detail === "string" ? result.detail : "Check the issue fields and try again.");
    }
    pendingIssueActions.delete(signature);
    onSuccess(result);
  } catch (failure) {
    error.textContent = failure.message || "Issue update failed. Try again.";
    error.hidden = false;
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
  }
}

function initIssues() {
  $("cancel-issue").addEventListener("click", () => $("create-issue-dialog").close());
  $("content").addEventListener("click", (event) => {
    const button = event.target.closest("[data-create-issue]");
    if (button) openIssueForm(button);
  });
  $("create-issue-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const draft = issueDraft;
    saveIssueAction(event.target, issueEndpoint(draft.scope), {title: $("issue-title").value.trim(), source: draft.source}, (result) => {
      $("create-issue-dialog").close();
      location.assign("?" + params({...state, view: "issues", ...draft.scope, issue: result.id, issueAfter: ""}));
    });
  });
  $("content").addEventListener("submit", (event) => {
    const form = event.target;
    if (!form.matches("[data-issue-assignment], [data-issue-note]")) return;
    event.preventDefault();
    const fields = new FormData(form);
    const body = form.matches("[data-issue-assignment]")
      ? {action: "assign", owner: fields.get("owner") || null}
      : {action: event.submitter?.value || "note", note: fields.get("note").trim()};
    body.expected_version = snapshot.issue.version;
    const issue = state.issue;
    saveIssueAction(form, issueEndpoint(state, "/actions"), body, () => {
      if (state.issue === issue) load(true);
    });
  });
}
