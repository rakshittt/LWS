
"use strict";

const paths = {
  grid: '<rect x="3.5" y="3.5" width="6" height="6" rx="1"/><rect x="14.5" y="3.5" width="6" height="6" rx="1"/><rect x="3.5" y="14.5" width="6" height="6" rx="1"/><rect x="14.5" y="14.5" width="6" height="6" rx="1"/>',
  layers: '<path d="m12 3-9 5 9 5 9-5-9-5Z"/><path d="m3 12 9 5 9-5M3 16l9 5 9-5"/>',
  chart: '<path d="M4 4v16h16M8 15l4-5 4 2 4-6"/>',
  list: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',
  shield: '<path d="M12 22s7-3 7-9V6l-7-3-7 3v7c0 6 7 9 7 9Z"/><path d="m9 12 2 2 4-4"/>',
  source: '<ellipse cx="12" cy="5.5" rx="8" ry="3.5"/><path d="M4 6v12c0 2 3.6 3.5 8 3.5s8-1.5 8-3.5V6M4 12c0 2 3.6 3.5 8 3.5s8-1.5 8-3.5"/>',
  prompt: '<path d="m5 6 6 6-6 6m8 0h6"/>',
  refresh: '<path d="M20 11a8 8 0 0 0-14-5L3 9m0-5v5h5m-4 4a8 8 0 0 0 14 5l3-3m0 5v-5h-5"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
  moon: '<path d="M20.4 15.4A8.4 8.4 0 0 1 8.6 3.6a8.9 8.9 0 1 0 11.8 11.8Z"/>',
  command: '<path d="M9 7V6a2 2 0 1 0-2 2h10a2 2 0 1 0-2-2v12a2 2 0 1 0 2-2H7a2 2 0 1 0 2 2V7Z"/>',
  calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4m8-4v4M3 10h18"/>',
  filter: '<path d="M4 6h16M7 12h10m-6 6h2"/>',
  dollar: '<path d="M12 2v20m5-15.5H9.5a2.75 2.75 0 0 0 0 5.5h5a2.75 2.75 0 0 1 0 5.5H7"/>',
  alert: '<path d="M10.3 4.3 2.8 18a2 2 0 0 0 1.7 3h15a2 2 0 0 0 1.7-3L13.7 4.3a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4m0 4h.01"/>',
  arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
  download: '<path d="M12 3v12m-4-4 4 4 4-4M4 16v4h16v-4"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
  search: '<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 4 4"/>',
};

function csrfHeaders() {
  const token = document.cookie.match(/(?:^|; )lws_csrf=([^;]*)/)?.[1];
  return token ? {"X-CSRF-Token": token} : {};
}

function icon(name, size = 16) {
  return `<svg class="icon" aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">${paths[name]}</svg>`;
}

const views = {
  finance: ["Finance", "dollar", "LLM finance", "Close the books, then see which API paths, models, and use cases charge the most."],
  overview: ["Overview", "grid", "Spend overview", "Priced calls, costly requests, and provider-bill health for the selected window."],
  investigate: ["Investigate", "search", "Investigate spend", "Compare closed UTC windows and trace a change back to individual calls."],
  issues: ["Issues", "list", "Spend issues", "Assign issues, review saved evidence, and record how each change was resolved."],
  reconciliation: ["Reconciliation", "layers", "Reconciliation", "Compare provider billing with LWS costs for each UTC day."],
  billing: ["Billing revisions", "source", "Billing revisions", "Inspect the exact provider import and ledger comparison for a UTC billing day."],
  spend: ["Spend explorer", "chart", "Spend explorer", "See which customers, features, models, teams, runs, and endpoints drive gateway cost."],
  requests: ["Calls", "list", "Calls", "Endpoint, token usage, and recorded dollars for each LLM request."],
  budgets: ["Budget activity", "shield", "Budget activity", "Review recorded reservations, settlements, and soft-limit events."],
  sources: ["Provider imports", "source", "Provider imports", "Review when billing data arrived and which scopes were refreshed."],
  corrections: ["Corrections", "layers", "Corrections", "Review historical charge corrections and their approval status."],
};
const providerNames = {openai: "OpenAI", anthropic: "Anthropic"};
const compatibleProviderNames = {
  gemini: "Google Gemini", groq: "Groq", mistral: "Mistral AI", deepseek: "DeepSeek", xai: "xAI",
  openrouter: "OpenRouter", together: "Together AI", fireworks: "Fireworks AI", cerebras: "Cerebras",
  huggingface: "Hugging Face", ollama: "Ollama", vllm: "vLLM",
};
const monochromeProviders = new Set(["openai", "anthropic", "groq", "ollama", "xai"]);
const reportStatuses = {
  over_threshold: ["Gap over 2%", "alert"],
  zero_baseline_mismatch: ["Provider reports zero", "alert"],
  within_threshold: ["Within 2%", "good"],
  provisional: ["Provisional", "warn"],
  provider_missing: ["Provider data missing", "warn"],
  ledger_missing: ["Ledger data missing", "warn"],
  ledger_unpriced: ["Ledger unpriced", "warn"],
  provider_adjustment: ["Provider adjustment", "violet"],
  provider_only: ["Provider only", "violet"],
};
const costLabels = {
  priced: "Priced", missing_usage: "Missing usage", invalid_usage: "Invalid usage",
  unsupported_usage: "Unsupported usage", unpriced: "Missing price",
};
const dimensions = ["customer", "feature", "model", "team", "env", "provider", "run_id", "endpoint", "modality"];
const investigationGroups = {
  customer: "Account", feature: "Feature", env: "Environment", team: "Team", model: "Model",
  provider: "Provider", run_id: "Run", endpoint: "Endpoint", modality: "Use case",
};
const filterLabels = {
  customer: "Account", feature: "Feature", env: "Environment", team: "Team", model: "Model",
  run_id: "Run", endpoint: "Endpoint", modality: "Use case",
};
const dimensionLabels = {
  customer: "Account", feature: "Feature", model: "Model", team: "Team",
  run_id: "Run", endpoint: "Endpoint", env: "Environment", provider: "Provider",
  modality: "Use case",
};
const useCaseLabels = {
  text_generation: "Text generation",
  voice_call: "Voice / audio",
  image_generation: "Image generation",
  video_generation: "Video generation",
  embedding: "Embeddings",
  other: "Other",
};
const windowKeys = ["window_days", "previous_end", "current_end"];
const drillKeys = ["start", "end", "after", "attempt", "ledger_revision"];
const dayRanges = [7, 14, 30, 90];
const MAX_REPORTS = 500;
const embedded = location.pathname === "/preview";
document.documentElement.classList.toggle("embedded", embedded);
const numberFormat = new Intl.NumberFormat("en-US");
const shortMoney = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
const dayFormat = new Intl.DateTimeFormat("en-US", {month: "short", day: "numeric", timeZone: "UTC"});
const datedFormat = new Intl.DateTimeFormat("en-US", {month: "short", day: "numeric", year: "numeric", timeZone: "UTC"});
const timeFormat = new Intl.DateTimeFormat("en-GB", {hour: "2-digit", minute: "2-digit", timeZone: "UTC", hourCycle: "h23"});
const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[character]));
const titleCase = (value) => String(value ?? "").replace(/_/g, " ").replace(/^./, (first) => first.toUpperCase());
const number = (value) => value == null ? "—" : numberFormat.format(value);
const money = (value) => value == null ? "—" : shortMoney.format(value);
const dateOnly = (value) => value ? dayFormat.format(new Date(String(value).slice(0, 10) + "T00:00:00Z")) : "—";
const fullDay = (value) => value ? datedFormat.format(new Date(String(value).slice(0, 10) + "T00:00:00Z")) : "—";
const utcTime = (value) => value ? timeFormat.format(new Date(value)) + " UTC" : "—";
const utcDateTime = (value) => value ? dateOnly(new Date(value).toISOString()) + " · " + utcTime(value) : "—";
const total = (rows, key) => rows.reduce((sum, row) => sum + (Number(row[key]) || 0), 0);
const observedTotal = (rows, key) => rows.some((row) => row[key] != null) ? total(rows, key) : null;
const providerID = /^[a-z][a-z0-9-]{0,47}$/;
const billingViews = new Set(["reconciliation", "sources"]);

function providerLabel(id) {
  if (Object.hasOwn(providerNames, id)) return providerNames[id];
  if (Object.hasOwn(compatibleProviderNames, id)) return compatibleProviderNames[id];
  return id;
}

function providerOptions(aliases = []) {
  const ids = ["openai", "anthropic"];
  if (billingViews.has(state.view)) return ids;
  return [...new Set([...ids, ...aliases.filter((id) => providerID.test(id) && id !== "all"),
    ...(state.provider === "all" ? [] : [state.provider])])];
}

function renderProviderOptions(aliases) {
  const field = $("provider");
  field.replaceChildren(new Option("All providers", "all"),
    ...providerOptions(aliases).map((id) => new Option(providerLabel(id), id)));
  field.value = state.provider;
}

function exactUsd(value) {
  if (value == null) return "—";
  const [before, after = ""] = String(value).split(".");
  const whole = before.replace(/^-/, "").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const decimal = after.replace(/0+$/, "").padEnd(2, "0");
  return (before.startsWith("-") ? "-" : "") + "$" + whole + "." + decimal;
}

function picoToUsd(pico, units = 12) {
  if (pico == null) return "—";
  const negative = String(pico).startsWith("-");
  const digits = String(pico).replace(/^-/, "").padStart(units + 1, "0");
  return (negative ? "-" : "") + exactUsd(digits.slice(0, -units) + "." + digits.slice(-units));
}

function readState() {
  const params = new URLSearchParams(location.search);
  const view = Object.hasOwn(views, params.get("view")) ? params.get("view") : "finance";
  const provider = params.get("provider") || "all";
  return {
    view,
    provider: providerID.test(provider) && (!billingViews.has(view) || Object.hasOwn(providerNames, provider))
      ? provider : "all",
    days: dayRanges.includes(Number(params.get("days"))) ? Number(params.get("days")) : 7,
    dimension: [...dimensions, ...Object.keys(investigationGroups)].includes(params.get("dimension")) ? params.get("dimension") : "customer",
    q: (params.get("q") || "").slice(0, 150),
    ...Object.fromEntries(["workspace", "project", ...windowKeys, ...drillKeys, ...Object.keys(filterLabels)]
      .map((key) => [key, params.get(key) || ""])),
    issue: params.get("issue") || "",
    issueStatus: ["open", "resolved"].includes(params.get("status")) ? params.get("status") : "all",
    issueAfter: params.get("issue_after") || "",
    billingScope: params.get("scope_id") || "",
    billingDay: params.get("day") || "",
    // Billing import IDs and application run tags have independent namespaces.
    billingRun: view === "billing" ? params.get("run_id") || "" : "",
    run_id: view === "billing" ? "" : params.get("run_id") || "",
    comparisonID: params.get("comparison_id") || "",
    billingBefore: params.get("before") || "",
    status: "all",
    demo: params.get("demo") === "1",
  };
}

let state = readState();
let snapshot = null;
let currentLoad;
let refreshing = false;
let selectedReport = null;
let selectedRequest = null;
let visibleReports = [];
let visibleRequests = [];
let resizeChart;
let theme = "light";
try {
  const saved = localStorage.getItem("lws-theme");
  if (saved === "dark" || saved === "light") theme = saved;
} catch {}
document.documentElement.dataset.theme = theme;

function params(settings = state) {
  const result = new URLSearchParams({view: settings.view, provider: settings.provider, days: settings.days});
  if (settings.demo) result.set("demo", "1");
  for (const key of ["workspace", "project"]) if (settings[key]) result.set(key, settings[key]);
  if (settings.view === "investigate") result.set("dimension", Object.hasOwn(investigationGroups, settings.dimension) ? settings.dimension : "customer");
  if (settings.view === "spend" || settings.view === "finance") {
    result.set("dimension", dimensions.includes(settings.dimension) ? settings.dimension : "customer");
  }
  if (settings.view === "issues") {
    if (settings.issue) result.set("issue", settings.issue);
    if (settings.issueStatus !== "all") result.set("status", settings.issueStatus);
    if (settings.issueAfter) result.set("issue_after", settings.issueAfter);
  }
  if (settings.view === "billing") {
    result.set("scope_id", settings.billingScope);
    result.set("day", settings.billingDay);
    if (settings.billingRun) result.set("run_id", settings.billingRun);
    if (settings.comparisonID) result.set("comparison_id", settings.comparisonID);
    if (settings.billingBefore) result.set("before", settings.billingBefore);
  }
  const keys = settings.view === "investigate" ? [...windowKeys, ...Object.keys(filterLabels)]
    : settings.view === "requests" ? ["q", ...drillKeys, ...Object.keys(filterLabels)] : [];
  for (const key of keys) if (settings[key]) result.set(key, settings[key]);
  return result;
}

function navLink(view, quick = false) {
  const [label, glyph] = views[view];
  const mobile = {
    finance: "Finance", requests: "Calls", reconciliation: "Reconcile",
    spend: "Spend", budgets: "Budgets", sources: "Imports", corrections: "Fix",
  }[view] || label;
  const query = params({...state, view});
  return `<a class="nav-link" href="?${query}" data-view="${view}" aria-label="${label}" title="${label}"
    ${state.view === view ? 'aria-current="page"' : ""}>${icon(glyph)}
    <span class="nav-full">${label}</span>${quick ? "" : `<span class="nav-short" aria-hidden="true">${mobile}</span>`}</a>`;
}

function appearance() {
  $("theme").innerHTML = icon(theme === "dark" ? "sun" : "moon", 15);
  $("theme").title = theme === "dark" ? "Use light appearance" : "Use dark appearance";
  $("theme").setAttribute("aria-label", $("theme").title);
}

function shell() {
  const [label, , heading, subtitle] = views[state.view];
  $("breadcrumb").textContent = label;
  $("page-title").textContent = heading;
  $("page-subtitle").textContent = subtitle;
  document.title = heading + " · LWS";
  $("navigation").innerHTML = '<span class="nav-label" aria-hidden="true">Workspace</span>'
    + ["finance", "requests", "overview", "spend", "investigate", "issues", "corrections", "reconciliation", "budgets"].map((view) => navLink(view)).join("")
    + '<span class="nav-label secondary" aria-hidden="true">Data</span>' + navLink("sources");
  renderProviderOptions(snapshot?.providers);
  renderProjects(snapshot?.scope);
  $("provider-field").hidden = ["issues", "billing", "corrections"].includes(state.view);
  $("days-field").hidden = ["investigate", "issues", "billing", "corrections"].includes(state.view) || (state.view === "requests" && state.start);
  $("days").value = String(state.days);
  const dataLabel = document.querySelector(".data-label");
  if (dataLabel) {
    dataLabel.innerHTML = `<span class="status-dot" aria-hidden="true"></span>${state.demo ? "Sample data" : "Live data"}`;
  }
  appearance();
}

function renderProjects(scope) {
  const select = $("project");
  $("project-field").hidden = !scope;
  select.replaceChildren(...(scope?.projects || []).map((row) => new Option(
    `${row.workspace_name} / ${row.project_name}`, row.project_id)));
  if (scope) select.value = scope.project_id;
}

function change(patch, push = false) {
  const from = state.view;
  state = {...state, ...patch};
  if (state.view === "billing" && Object.hasOwn(patch, "project")) state.view = "reconciliation";
  if (state.view !== from && state.view !== "requests") {
    for (const key of drillKeys) state[key] = "";
    state.q = "";
  }
  if (Object.keys(patch).some((key) => ["provider", "days", "project", "q"].includes(key))) {
    state.after = state.attempt = state.ledger_revision = "";
  }
  if (Object.hasOwn(patch, "project")) state.issue = state.issueAfter = "";
  if (billingViews.has(state.view) && !Object.hasOwn(providerNames, state.provider)) state.provider = "all";
  if (state.view !== from || Object.hasOwn(patch, "provider")) {
    selectedReport = null;
    selectedRequest = null;
    state.status = "all";
  }
  history[push ? "pushState" : "replaceState"]({}, "", "?" + params());
  if ($("quick-dialog").open) $("quick-dialog").close();
  shell();
  load();
  if (state.view !== from) {
    $("workspace").focus({preventScroll: true});
    window.scrollTo(0, 0);
  }
}

async function load(keep = false) {
  currentLoad?.abort();
  const controller = new AbortController();
  currentLoad = controller;
  refreshing = true;
  $("refresh").disabled = true;
  $("content").setAttribute("aria-busy", "true");
  if (!keep) {
    resizeChart?.disconnect();
    $("content").innerHTML = '<div class="initial-panel">Loading workspace…</div>';
  }
  try {
    const endpoint = state.view === "issues" ? issueEndpoint(state)
      : state.view === "corrections"
        ? "/api/corrections?" + new URLSearchParams({
          workspace: state.workspace, project: state.project, ...(state.demo ? {demo: "1"} : {}),
        })
        : (state.view === "billing" ? "/api/billing/revisions?" : "/api/console?") + params();
    const response = await fetch(endpoint, {signal: controller.signal, cache: "no-store"});
    if (controller.signal.aborted) return;
    snapshot = await response.json();
    if (controller.signal.aborted) return;
    if (!response.ok) snapshot = {
      status: {401: "signin", 403: "forbidden", 404: "missing", 422: "invalid"}[response.status] || "unavailable",
      detail: typeof snapshot.detail === "string" ? snapshot.detail : "Check the selected filters and try again.",
    };
  } catch (error) {
    if (controller.signal.aborted) return;
    snapshot = {status: "unavailable"};
  } finally {
    if (currentLoad === controller) {
      refreshing = false;
      $("refresh").disabled = false;
      $("content").setAttribute("aria-busy", "false");
      renderProviderOptions(snapshot?.providers);
      if (snapshot?.scope) {
        state.workspace = snapshot.scope.workspace_id;
        state.project = snapshot.scope.project_id;
        history.replaceState({}, "", "?" + params());
      }
      renderProjects(snapshot?.scope);
      render();
      $("announcement").textContent = snapshot?.status === "ok" ? "Data loaded" : "Data unavailable";
    }
  }
}

function badge(label, tone = "") {
  return `<span class="badge ${tone}">${esc(label)}</span>`;
}

function providerName(provider) {
  const label = providerLabel(provider);
  const known = Object.hasOwn(providerNames, provider) || Object.hasOwn(compatibleProviderNames, provider);
  const mark = known
    ? `<img src="/assets/providers/${provider}.svg" alt="" ${monochromeProviders.has(provider) ? 'class="mono"' : ""}>`
    : esc(label.slice(0, 1).toUpperCase());
  return `<span class="provider-name"><span class="provider-mark ${provider === "anthropic" ? "anthropic" : ""}" aria-hidden="true">${mark}</span>${esc(label)}</span>`;
}

function reportStatus(row) {
  if (row.comparison_status) return row.comparison_status;
  if (row.amount_usd == null) return "provider_missing";
  return row.ready ? "provider_only" : "provisional";
}
function flagged(row) { return ["over_threshold", "zero_baseline_mismatch"].includes(reportStatus(row)); }

function coverageFinding(row) {
  return row.coverage_status === "mismatch" || row.unresolved_attempts > 0 || row.comparison_status === "ledger_missing";
}

function needsReview(row) {
  return flagged(row) || row.source_difference_usd != null || row.primary_missing || coverageFinding(row);
}

function coverageFindings(check) {
  if (!check) return [];
  return [
    [check.missing_web, "missing web call"],
    [check.missing_job, "missing background job"],
    [check.unexpected, "unexpected attempt ID"],
    [check.duplicate_ids, "extra occurrence of a reported ID", "extra occurrences of reported IDs"],
  ].filter(([count]) => count > 0)
    .map(([count, label, plural]) => number(count) + " " + (count === 1 ? label : plural || label + "s"));
}

function coverageDetails(row) {
  if (!row.ledger_revision) return "";
  const check = row.coverage_check;
  if (!check) {
    const note = row.coverage_status === "unavailable"
      ? "Coverage checks are unavailable. Ask the database administrator to check the reporting grants."
      : "No independent check is saved for these calls. A matching bill alone cannot confirm every call was recorded.";
    return `<h3>Independent coverage</h3><p>${note}</p>`;
  }
  const counts = [
    ["Web calls matched", check.expected_web ? number(check.expected_web - check.missing_web) + " of " + number(check.expected_web) : "None listed"],
    ["Jobs matched", check.expected_job ? number(check.expected_job - check.missing_job) + " of " + number(check.expected_job) : "None listed"],
    ["Unexpected IDs", number(check.unexpected)],
    ["Extra occurrences of reported IDs", number(check.duplicate_ids)],
    ["Checked ledger", esc(check.checked_revision)],
    ["Checked at", utcDateTime(check.checked_at)],
  ];
  return `<h3>Independent coverage · Check ${esc(check.id)}</h3>
    <p>${row.coverage_status === "matched" ? "All IDs in the local list matched the ledger."
      : "The local attempt list and ledger differ. Review the missing or extra calls separately from the dollar gap."}</p>
    ${details(counts)}`;
}

function reportBadge(row) {
  const status = badge(...(reportStatuses[reportStatus(row)] || [titleCase(reportStatus(row)), ""]));
  if (row.primary_missing) return status + `<span class="cell-note">${esc(row.primary_source.toUpperCase())} primary unavailable</span>`;
  const warnings = [];
  if (row.coverage_status === "mismatch") warnings.push("Attempt mismatch");
  if (row.unresolved_attempts > 0 && row.ledger_priced_attempts > 0) warnings.push("Partly priced");
  return status + warnings.map(label => `<span class="cell-note">${badge(label, "warn")}</span>`).join("")
    + (row.is_current && row.source_difference_usd != null
    ? `<span class="cell-note">${badge("Source discrepancy · " + exactUsd(row.source_difference_usd), "warn")}</span>` : "");
}

function empty(title, message, actions = "", glyph = "layers") {
  return `<div class="empty"><span class="empty-icon">${icon(glyph, 18)}</span><h3>${title}</h3><p>${message}</p>${actions ? `<div class="actions">${actions}</div>` : ""}</div>`;
}

function panelHead(title, blurb = "", actions = "") {
  return `<div class="panel-head"><div><h2>${title}</h2>${blurb ? `<p>${blurb}</p>` : ""}</div>${actions}</div>`;
}

function metric(label, value, caption, glyph, skin = "") {
  return `<div class="metric"><div class="metric-top"><span class="metric-icon ${skin}">${icon(glyph, 15)}</span>${label}</div><strong>${value}</strong><small>${caption}</small></div>`;
}

function table(headers, body, footer = "") {
  const head = headers.map(([name, align]) => `<th scope="col"${align ? ' class="align-number"' : ""}>${name}</th>`).join("");
  return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>${footer ? `<p class="table-footer">${footer}</p>` : ""}`;
}

function reportTable(rows, isOverview = false) {
  if (!rows.length) return empty("No billing days to show", "Try a longer date range, another provider, or clear a reconciliation filter.");
  const body = rows.map((row, index) => {
    const scope = `<span class="cell-note">${esc(row.scope_id)}</span>`;
    const day = `<button class="row-key" data-report="${index}" aria-label="${esc(fullDay(row.day_utc) + " " + row.provider + " " + row.scope_id)}">${dateOnly(row.day_utc)}</button>`;
    const gap = row.gap_ratio == null ? "—" : (Number(row.gap_ratio) * 100).toFixed(2) + "%";
    const recordStatus = reportBadge(row) + (row.latest_status === "failed" ? '<span class="cell-note">Refresh failed. Showing last saved result.</span>' : "");
    const coverage = row.coverage_status ? badge(coverageLabel(row.coverage_status),
      row.coverage_status === "matched" ? "good" : row.coverage_status === "mismatch" ? "warn" : "") : "—";
    return `<tr${!isOverview && reportKey(row) === selectedReport ? ' class="selected"' : ""}><td>${day}</td>
      <td>${providerName(row.provider)}${isOverview ? "" : scope}</td><td class="align-number number-strong">${exactUsd(row.amount_usd)}</td>
      <td class="align-number">${exactUsd(row.ledger_usd)}</td>
      ${isOverview ? `<td class="align-number">${gap}</td>` : `<td class="align-number">${exactUsd(row.difference_usd)}</td><td>${coverage}</td>`}
      <td>${recordStatus}</td></tr>`;
  }).join("");
  const headings = [["UTC day"], ["Provider"], ["Provider cost", true], ["LWS cost", true]];
  if (isOverview) headings.push(["Gap", true]);
  else headings.push(["Difference", true], ["Coverage"]);
  headings.push(["Status"]);
  return table(headings, body);
}

function tokenPair(usage) {
  if (!usage) return "—";
  const input = usage.input_tokens ?? usage.prompt_tokens;
  const output = usage.output_tokens ?? usage.completion_tokens;
  if (input == null && output == null) return "—";
  return `${number(input ?? 0)} in · ${number(output ?? 0)} out`;
}

function optimizeTip(message, href, label) {
  return `<aside class="optimize-tip"><p>${message}</p><a class="inline-link" href="${href}">${label} ${icon("arrow", 12)}</a></aside>`;
}

function callsHref(filters = {}) {
  return "?" + params({
    ...state, view: "requests", q: "", after: "", attempt: "",
    customer: "", feature: "", env: "", team: "", model: "", run_id: "", endpoint: "", modality: "",
    ...filters,
  });
}

function groupLabel(label) {
  if (label === "unattributed") return "Unattributed";
  return useCaseLabels[label] || label || "—";
}

function shareCell(amount, cost) {
  const share = cost > 0 && amount != null ? Number(amount) / cost : null;
  if (share == null) return "—";
  return `<progress class="metric-progress" value="${share}" max="1" aria-label="Share of spend"></progress> ${(share * 100).toFixed(1)}%`;
}

function insightsFeed(cards, compact = false) {
  if (!cards?.length) return "";
  const items = cards.map((card) => {
    const href = card.href?.startsWith("?")
      ? "?" + params({...state, ...Object.fromEntries(new URLSearchParams(card.href.slice(1)))})
      : (card.href || "/docs#optimize");
    return `<article class="insight-card${compact ? " compact" : ""}">
      <h3>${esc(card.title)}</h3>
      <p>${esc(card.detail)}</p>
      <a class="inline-link" href="${esc(href)}">${esc(card.action || "Learn more")} ${icon("arrow", 12)}</a>
    </article>`;
  }).join("");
  return `<section class="panel insights-panel">${panelHead(compact ? "Next actions" : "Insights",
    compact ? "Rule-based tips from this window" : "Based on recorded charges and usage in this window")}
    <div class="insight-grid">${items}</div></section>`;
}

function financeGroupRows(groups, cost, dimension) {
  return (groups || []).map((group) => {
    const label = groupLabel(group.label);
    const href = callsHref({[dimension]: group.label || ""});
    return `<tr><td><a class="row-key" href="${esc(href)}"><strong>${esc(label)}</strong></a></td>
      <td class="align-number">${number(group.requests)}</td><td class="align-number">${number(group.priced)}</td>
      <td class="align-number number-strong">${exactUsd(group.amount_usd)}</td>
      <td class="align-number">${shareCell(group.amount_usd, cost)}</td></tr>`;
  }).join("");
}

function coverageLabel(status) {
  return {matched: "Matched", mismatch: "Mismatch", unverified: "Unverified", unavailable: "Unavailable"}[status] || titleCase(status);
}

function queueList(items, emptyText) {
  if (!items.length) return `<p class="empty-inline">${emptyText}</p>`;
  return `<div class="queue-list">${items.join("")}</div>`;
}

function priceBookPanel(prices) {
  const versions = prices?.versions || [];
  if (!prices?.available) {
    return `<section class="panel table-panel finance-split">${panelHead("Price books", "Registered rate cards used to price calls")}
      ${empty("Price books unavailable", "Grant SELECT on price_versions to list registered books.", "", "dollar")}</section>`;
  }
  const body = versions.map((row) => `<tr>
    <td><strong>${esc(row.version)}</strong><span class="cell-note monospace">${esc(row.sha256)}</span></td>
    <td>${utcDateTime(row.effective_from)}</td>
    <td class="align-number">${number(row.calls)}</td></tr>`).join("");
  return `<section class="panel table-panel finance-split">${panelHead("Price books", "Registered versions, hashes, and calls priced in this window")}
    ${versions.length ? table([["Version / SHA-256"], ["Effective"], ["Calls", true]], body)
      : empty("No price books", "The writer registers a book when the first priced call is stored.", "", "dollar")}</section>`;
}

function financeCloseStrip() {
  const close = snapshot.close || {};
  const health = snapshot.finance?.health || {};
  const coverage = close.coverage || {};
  const unpriced = Number(health.missing_usage || 0) + Number(health.invalid_usage || 0)
    + Number(health.unsupported_usage || 0) + Number(health.unpriced || 0);
  const issues = close.issues;
  const corrections = close.corrections;
  return `<div class="metrics close" aria-label="Financial close">
    ${metric("Provider billed", exactUsd(close.provider_usd), (snapshot.reports || []).length ? "Imported provider totals" : "No provider bills in this window", "layers")}
    ${metric("LWS priced ledger", snapshot.permissions.ledger ? exactUsd(health.priced_usd) : "—",
      snapshot.permissions.ledger ? `${number(health.priced)} priced calls` : "Ledger access required", "dollar", "violet")}
    ${metric("Unexplained difference", exactUsd(close.difference_usd), "Provider minus LWS", "alert",
      close.difference_usd && Number(close.difference_usd) !== 0 ? "orange" : "")}
    ${metric("Days needing review", number(close.review_days), "Flagged billing days", "alert", close.review_days ? "orange" : "green")}
    ${metric("Coverage", coverage.unavailable ? "Unavailable" : `${number(coverage.matched || 0)} matched`,
      `${number(coverage.mismatch || 0)} mismatch · ${number(coverage.unverified || 0)} unverified`, "shield",
      coverage.mismatch ? "orange" : "green")}
    ${metric("Unpriced calls", snapshot.permissions.ledger ? number(unpriced) : "—",
      snapshot.permissions.ledger ? `${number(health.missing_usage)} missing usage · ${number(health.unpriced)} missing price` : "Ledger access required",
      "list", unpriced ? "orange" : "green")}
    ${metric("Unattributed customers", snapshot.permissions.ledger ? exactUsd(health.unattributed_customer_usd) : "—",
      "Priced spend without X-Gw-Customer", "layers", "orange")}
    ${metric("Unattributed features", snapshot.permissions.ledger ? exactUsd(health.unattributed_feature_usd) : "—",
      "Priced spend without X-Gw-Feature", "layers", "orange")}
    ${metric("Open issues", issues ? number(issues.open) : "—", issues ? "Spend issues still open" : "Issue inbox grants required", "list")}
    ${metric("Pending corrections", corrections ? number(corrections.pending) : "—",
      corrections ? "Queued, ready, or awaiting approval" : "Correction grants required", "dollar")}
  </div>`;
}

function financeQueues() {
  const close = snapshot.close || {};
  const flagged = (close.flagged_days || []).map((row) => `<a class="queue-item" href="${billingRevisionHref(row)}">
    <span>${fullDay(row.day_utc)} · ${esc(providerLabel(row.provider))}<span class="cell-note">${esc(row.scope_id)}</span></span>
    <span>${exactUsd(row.difference_usd)}</span></a>`);
  const mismatches = (snapshot.reports || []).filter((row) => row.coverage_status === "mismatch").slice(0, 8).map((row) => {
    const href = row.ledger_revision
      ? "?" + esc(params({...state, view: "requests", start: row.day_utc, end: row.day_utc, ledger_revision: row.ledger_revision, provider: row.provider}))
      : billingRevisionHref(row);
    return `<a class="queue-item" href="${href}"><span>${fullDay(row.day_utc)} · ${esc(row.scope_id)}</span><span>Coverage mismatch</span></a>`;
  });
  const issues = (close.issues?.latest || []).map((row) => `<a class="queue-item" href="${issueHref({issue: row.id})}">
    <span>${esc(row.title)}</span><span>${esc(row.owner_subject || "Unassigned")}</span></a>`);
  const corrections = (close.corrections?.latest || []).map((row) => `<a class="queue-item" href="?${esc(params({...state, view: "corrections"}))}">
    <span>${esc(row.model)}</span><span>${esc(titleCase(row.status))}</span></a>`);
  const failed = (close.imports?.failed_rows || []).map((row) => `<a class="queue-item" href="?${esc(params({...state, view: "sources"}))}" data-view="sources">
    <span>${fullDay(row.day_utc)} · ${esc(providerLabel(row.provider))}</span><span>Refresh failed</span></a>`);
  const feeds = (close.feed_alerts || []).map((row) => `<a class="queue-item" href="?${esc(params({...state, view: "sources"}))}" data-view="sources">
    <span>${esc(row.id)} · ${esc(row.scope_id)}</span>
    <span>${number(row.delayed)} delayed · ${number(row.unpriced)} unpriced · ${number(row.rejected)} rejected</span></a>`);
  return `<div class="split finance-split">
    <section class="panel">${panelHead("Flagged billing days", "Open the saved comparison for that UTC day",
      '<a class="button subtle" href="?view=reconciliation" data-view="reconciliation">Reconciliation</a>')}
      ${queueList(flagged, "No billing days need review in this window.")}</section>
    <section class="panel">${panelHead("Coverage mismatches", "Independent attempt lists that do not match the ledger")}
      ${queueList(mismatches, "No coverage mismatches in this window.")}</section>
  </div>
  <div class="split finance-split">
    <section class="panel">${panelHead("Open issues", "Investigations still waiting on an owner or resolution",
      '<a class="button subtle" href="?view=issues" data-view="issues">Issues</a>')}
      ${close.issues ? queueList(issues, "No open issues.") : '<p class="empty-inline">Issue inbox grants are required to list open issues.</p>'}</section>
    <section class="panel">${panelHead("Pending corrections", "Drafts waiting on preview, approval, or publish",
      '<a class="button subtle" href="?view=corrections" data-view="corrections">Corrections</a>')}
      ${close.corrections ? queueList(corrections, "No correction drafts.") : '<p class="empty-inline">Correction grants are required to list drafts.</p>'}</section>
  </div>
  <div class="split finance-split">
    <section class="panel">${panelHead("Import health", close.imports?.last_success ? "Last import " + utcDateTime(close.imports.last_success) : "No imports in this window",
      '<a class="button subtle" href="?view=sources" data-view="sources">Provider imports</a>')}
      ${queueList(failed, close.imports?.primary_missing_days ? number(close.imports.primary_missing_days) + " days missing the primary source." : "Latest imports succeeded.")}</section>
    <section class="panel">${panelHead("Feed health", "Delayed, unpriced, or rejected reporting receipts")}
      ${queueList(feeds, "No feed delays, unpriced receipts, or rejects.")}</section>
  </div>`;
}

function finance() {
  const finance = snapshot.finance || {};
  const health = finance.health || {};
  const cost = Number(health.priced_usd || 0);
  const requests = Number(health.requests || 0);
  const close = financeCloseStrip() + financeQueues() + priceBookPanel(snapshot.prices);
  if (!snapshot.permissions.ledger) {
    const bills = (snapshot.reports || []).slice(0, MAX_REPORTS);
    return `${close}${capability("Product cost")}${bills.length ? `<section class="panel table-panel">${panelHead("Provider spend",
      "Daily bills from the selected source. Customer and feature costs require call records.")}
      ${table([["UTC day"], ["Provider"], ["Primary"], ["Billed USD", true], ["Status"]], bills.map((bill) => `<tr>
        <td><a class="row-key" href="${billingRevisionHref(bill)}">${fullDay(bill.day_utc)}</a></td>
        <td>${providerName(bill.provider)}<span class="cell-note">${esc(bill.scope_id)}</span></td>
        <td>${esc((bill.primary_source || "").toUpperCase())}</td>
        <td class="align-number">${exactUsd(bill.amount_usd)}</td>
        <td>${reportBadge(bill)}</td></tr>`).join(""))}</section>` : ""}`;
  }
  if (!requests) {
    const bills = (snapshot.reports || []).slice(0, MAX_REPORTS);
    const setupLink = '<a class="button" data-view="sources" href="?view=sources">Provider imports</a>';
    if (!bills.length) return `${close}<section class="panel">${empty("Connect billing to see daily spend",
      "Choose one project or workspace. You can add call records later or change the date range.",
      setupLink, "chart")}</section>`;
    const rows = bills.map((bill) => `<tr>
      <td><a class="row-key" href="${billingRevisionHref(bill)}">${fullDay(bill.day_utc)}</a></td>
      <td>${providerName(bill.provider)}<span class="cell-note">${esc(bill.scope_id)}</span></td>
      <td>${esc(bill.primary_source.toUpperCase())}</td>
      <td class="align-number">${exactUsd(bill.amount_usd)}</td>
      <td>${reportBadge(bill)}${bill.latest_status === "failed" ? badge("Refresh failed", "warn") : ""}</td></tr>`).join("");
    return `${close}<section class="panel table-panel">${panelHead("Provider spend",
        "Daily bills from the selected source. Customer and feature costs require call records.", setupLink)}
      ${table([["UTC day"], ["Provider"], ["Primary"], ["Billed USD", true], ["Status"]], rows,
        snapshot.reports.length > MAX_REPORTS ? "Showing the latest 500 billing days or scopes." : "")}</section>`;
  }
  const priced = Number(health.priced || 0);
  const drivers = finance.cost_drivers || [];
  const tokens = finance.token_drivers || {};
  const driverBody = drivers.map((row) => `<tr>
    <td><strong>${esc(titleCase(row.component))}</strong></td>
    <td class="align-number">${number(row.tokens)}</td>
    <td class="align-number number-strong">${exactUsd(row.amount_usd)}</td>
    <td class="align-number">${shareCell(row.amount_usd, cost)}</td></tr>`).join("");
  const tokenBody = [
    ["Input", tokens.input_tokens], ["Output", tokens.output_tokens],
    ["Reasoning", tokens.reasoning_tokens], ["Cache read", tokens.cached_read_tokens],
  ].map(([label, value]) => `<tr><td>${label}</td><td class="align-number">${number(value)}</td></tr>`).join("");
  const featureBody = financeGroupRows(finance.feature_mix, cost, "feature");
  const useCaseBody = financeGroupRows(finance.use_case_mix, cost, "modality");
  const modelBody = (finance.top_models || []).map((group) => {
    const href = callsHref({model: group.label || ""});
    const modality = useCaseLabels[group.modality] || group.modality || "—";
    return `<tr><td><a class="row-key" href="${esc(href)}"><strong>${esc(group.label || "—")}</strong></a>
      <span class="cell-note">${esc(modality)}</span></td>
      <td class="align-number">${number(group.requests)}</td><td class="align-number">${number(group.priced)}</td>
      <td class="align-number number-strong">${exactUsd(group.amount_usd)}</td>
      <td class="align-number">${shareCell(group.amount_usd, cost)}</td></tr>`;
  }).join("");
  const runBody = financeGroupRows(finance.top_runs, cost, "run_id");
  const endpointBody = financeGroupRows(finance.top_endpoints, cost, "endpoint");
  const pathBody = (finance.api_paths || []).map((row) => {
    const href = callsHref({endpoint: row.endpoint || "", model: row.model || ""});
    return `<tr><td><a class="row-key" href="${esc(href)}"><strong>${esc(row.endpoint || "—")}</strong></a>
      <span class="cell-note">${esc(row.model || "—")} · ${esc(useCaseLabels[row.modality] || row.modality || "—")}</span></td>
      <td class="align-number">${number(row.requests)}</td><td class="align-number">${number(row.priced)}</td>
      <td class="align-number number-strong">${exactUsd(row.amount_usd)}</td>
      <td class="align-number">${exactUsd(row.avg_usd_per_priced_call)}</td>
      <td class="align-number">${shareCell(row.amount_usd, cost)}</td></tr>`;
  }).join("");
  const useCaseTotals = Object.fromEntries((finance.use_case_mix || []).map((row) => [row.label, Number(row.amount_usd) || 0]));
  const modelUseBody = (finance.model_use_cases || []).map((row) => {
    const href = callsHref({model: row.model || "", modality: row.modality || ""});
    return `<tr><td><a class="row-key" href="${esc(href)}"><strong>${esc(useCaseLabels[row.modality] || row.modality || "—")}</strong></a>
      <span class="cell-note">${esc(row.model || "—")}</span></td>
      <td class="align-number">${number(row.requests)}</td>
      <td class="align-number number-strong">${exactUsd(row.amount_usd)}</td>
      <td class="align-number">${shareCell(row.amount_usd, useCaseTotals[row.modality] || 0)}</td>
      <td class="align-number">${shareCell(row.amount_usd, cost)}</td>
      <td class="align-number">${exactUsd(row.avg_usd_per_priced_call)}</td></tr>`;
  }).join("");
  const costlyBody = (snapshot.costly_requests || []).map((row) => `<tr>
    <td><a class="row-key" href="?${esc(params({...state, view: "requests", attempt: row.attempt_id || "", q: row.request_id || ""}))}">${esc(row.request_id)}</a>
      <span class="cell-note">${esc(row.endpoint || "—")} · ${utcDateTime(row.started_at)}</span></td>
    <td>${esc(row.model)}<span class="cell-note">${tokenPair(row.usage)}</span></td>
    <td class="align-number number-strong">${picoToUsd(row.cost_pico_usd)}</td></tr>`).join("");
  const featureModelBody = (finance.feature_models || []).slice(0, 20).map((row) => {
    const href = callsHref({feature: row.feature || "", model: row.model || "", provider: row.provider || ""});
    return `<tr><td><a class="row-key" href="${esc(href)}"><strong>${esc(groupLabel(row.feature))}</strong></a>
      <span class="cell-note">${esc(providerLabel(row.provider))} · ${esc(row.model || "—")}</span></td>
      <td class="align-number">${number(row.calls)}</td>
      <td class="align-number number-strong">${exactUsd(row.amount_usd)}</td>
      <td class="align-number">${number(row.inputs)} / ${number(row.outputs)}</td>
      <td class="align-number">${number(row.cached)}</td>
      <td>${row.complete ? badge("Complete", "good") : badge("Partial", "warn")}</td></tr>`;
  }).join("");
  return `${close}${insightsFeed(finance.insights)}
  <div class="metrics compact">
    ${metric("Priced spend", priced ? exactUsd(health.priced_usd) : "—", health.corrected ? `${number(health.corrected)} calls with published corrections` : "Recorded calls in this window", "dollar", "violet")}
    ${metric("Priced call rate", requests ? `${((priced / requests) * 100).toFixed(0)}%` : "—",
      `${number(priced)} / ${number(requests)} calls`, "list", "green")}
    ${metric("Use cases", number((finance.use_case_mix || []).length), "Text, voice, image, video, embeddings", "chart")}
  </div>
  <section class="panel table-panel finance-split">${panelHead("Costliest API paths", "Endpoint, model, and use case ranked by priced spend")}
    ${pathBody ? table([["API path"], ["Calls", true], ["Priced", true], ["Cost", true], ["Avg / call", true], ["Share", true]], pathBody)
      : empty("No API paths", "Priced calls with endpoints appear here.", "", "list")}</section>
  <section class="panel table-panel finance-split">${panelHead("Models by use case", "Which LLMs ran each product use case, and what they cost")}
    ${modelUseBody ? table([["Use case / model"], ["Calls", true], ["Cost", true], ["Use-case share", true], ["Window share", true], ["Avg / call", true]], modelUseBody)
      : empty("No model distribution", "Route traffic through the gateway to see models by use case.", "", "chart")}</section>
  <div class="split finance-split">
    <section class="panel table-panel">${panelHead("Costliest calls", "Highest priced requests in this window",
      '<a class="button subtle" href="?' + esc(params({...state, view: "requests"})) + '" data-view="requests">All calls</a>')}
      ${costlyBody ? table([["Request"], ["Model / tokens"], ["Cost", true]], costlyBody)
        : empty("No priced calls", "Priced requests appear here.", "", "list")}</section>
    <section class="panel table-panel">${panelHead("Feature and model", "Product surface, provider, model, tokens, and cache")}
      ${featureModelBody ? table([["Feature / model"], ["Calls", true], ["Cost", true], ["In / out", true], ["Cache", true], ["Evidence"]], featureModelBody)
        : empty("No feature-model spend", "Tag X-Gw-Feature to see which models each surface uses.", "", "chart")}</section>
  </div>
  <div class="split finance-split">
    <section class="panel table-panel">${panelHead("Use case mix", "Inferred from model + endpoint (voice, image, video, text)—no prompt storage")}
      ${useCaseBody ? table([["Use case"], ["Calls", true], ["Priced", true], ["Cost", true], ["Share", true]], useCaseBody)
        : empty("No use-case spend", "Route multimodal traffic through the gateway.", "", "chart")}</section>
    <section class="panel table-panel">${panelHead("Feature mix", "Share of priced $ by product surface (X-Gw-Feature)")}
      ${featureBody ? table([["Feature"], ["Calls", true], ["Priced", true], ["Cost", true], ["Share", true]], featureBody)
        : empty("No feature spend", "Route traffic with X-Gw-Feature tags.", "", "chart")}</section>
  </div>
  <div class="split finance-split">
    <section class="panel table-panel">${panelHead("Cost drivers", "Line-item $ from cost evidence (input, output, cache, reasoning)")}
      ${driverBody ? table([["Component"], ["Tokens", true], ["Cost", true], ["Share", true]], driverBody)
        : empty("No priced line items", "Priced calls with cost_evidence appear here.", "", "dollar")}</section>
    <section class="panel table-panel">${panelHead("Token drivers", "Recorded input, output, reasoning, and cache-read tokens")}
      ${table([["Tokens"], ["Count", true]], tokenBody)}</section>
  </div>
  <div class="split finance-split">
    <section class="panel table-panel">${panelHead("Top models", "Models by priced spend, with inferred use case")}
      ${modelBody ? table([["Model / use case"], ["Calls", true], ["Priced", true], ["Cost", true], ["Share", true]], modelBody)
        : empty("No models", "", "", "chart")}</section>
    <section class="panel table-panel">${panelHead("Top endpoints", "API routes that burn money")}
      ${endpointBody ? table([["Endpoint"], ["Calls", true], ["Priced", true], ["Cost", true], ["Share", true]], endpointBody)
        : empty("No endpoints", "", "", "list")}</section>
  </div>
  <div class="split finance-split">
    <section class="panel table-panel">${panelHead("Top runs", "Agent / session run IDs")}
      ${runBody ? table([["Run"], ["Calls", true], ["Priced", true], ["Cost", true], ["Share", true]], runBody)
        : empty("No run tags", "Send X-Gw-Run-Id for agent paths.", "", "list")}</section>
  </div>`;
}

function overview() {
  const reports = (snapshot.reports || []).slice(0, MAX_REPORTS);
  const ledger = snapshot.ledger || [];
  const groups = snapshot.groups || [];
  const costly = snapshot.costly_requests || [];
  const providerCost = observedTotal(reports, "amount_usd");
  const gatewayCost = observedTotal(ledger, "amount_usd");
  const provisional = reports.filter((row) => reportStatus(row) === "provisional").length;
  const gaps = reports.filter(needsReview).length;
  const callCount = snapshot.permissions.ledger ? total(ledger, "requests") : null;
  const priced = snapshot.permissions.ledger ? total(ledger, "priced") : null;
  const timed = total(ledger, "timed_deliveries");
  const delayed = total(ledger, "delayed_deliveries");
  const attributed = total(ledger, "attributed");
  visibleReports = reports.slice(0, 6);
  const amounts = Object.keys(providerNames).map((provider) => ({
    provider, amount: observedTotal(reports.filter((row) => row.provider === provider), "amount_usd"),
  })).filter((item) => item.amount != null);
  const span = dateOnly(snapshot.start) + " – " + dateOnly(snapshot.end) + " · UTC";
  const unattributed = groups.find((row) => row.label === "unattributed");
  const topGroup = groups.find((row) => row.label !== "unattributed");
  const tip = unattributed && gatewayCost > 0 && Number(unattributed.amount_usd) / gatewayCost > 0.15
    ? optimizeTip("Unattributed spend is high in this window. Require X-Gw-Customer / X-Gw-Feature so owners can optimize.",
      "/docs#attribution", "Attribution headers")
    : topGroup
      ? optimizeTip(`Largest driver right now: ${esc(topGroup.label)} (${exactUsd(topGroup.amount_usd)}). Open Finance or Calls to review that surface.`,
        "?" + esc(params({...state, view: "finance"})), "Open Finance")
      : optimizeTip("Start from Finance: see feature mix, cost drivers, and next actions—then drill into Calls.",
        "?" + esc(params({...state, view: "finance"})), "Open Finance");
  const costlyBody = costly.map((row, index) => `<tr>
    <td><a class="row-key" href="?${esc(params({...state, view: "requests", attempt: row.attempt_id || "", q: row.request_id || ""}))}">${esc(row.request_id)}</a>
      <span class="cell-note">${esc(row.endpoint || "—")} · ${utcDateTime(row.started_at)}</span></td>
    <td>${esc(row.model)}<span class="cell-note">${tokenPair(row.usage)}</span></td>
    <td class="align-number number-strong">${picoToUsd(row.cost_pico_usd)}</td></tr>`).join("");

  return `${insightsFeed(snapshot.insights, true)}<div class="metrics" aria-label="Spend and coverage">
    ${metric("Recorded cost", exactUsd(gatewayCost), snapshot.permissions.ledger ? "Priced usage in this window" : "Ledger access required", "dollar", "violet")}
    ${metric("Priced calls", number(priced), callCount == null ? "Ledger access required" : number(callCount) + " total stored", "list", "green")}
    ${metric("Provider spend", exactUsd(providerCost), (snapshot.reports || []).length > MAX_REPORTS
      ? "Latest 500 billing records" : provisional ? number(provisional) + " provisional billing days" : "Imported provider totals", "layers")}
    ${metric("Needs review", number(reports.length ? gaps : null), "Flagged provider days", "alert", "orange")}
    </div>${tip}
    ${callCount ? `<div class="ledger-health"><strong>Ledger delivery</strong>
    <span>${number(callCount)} stored</span><span>${number(delayed)} over 5 min</span>
    <span>${number(attributed)} customer-tagged</span>
    ${callCount > timed ? `<span>${number(callCount - timed)} without delivery timing</span>` : ""}</div>` : ""}
    <section class="panel table-panel">${panelHead("Costliest calls", "Highest priced requests in this window",
      '<a class="button subtle" href="?' + esc(params({...state, view: "requests"})) + '" data-view="requests">All calls ' + icon("arrow", 13) + "</a>")}
      ${costly.length ? table([["Request"], ["Model / tokens"], ["Cost", true]], costlyBody)
        : empty("No priced calls yet", "Connect a reporting feed or gateway, then refresh.",
          '<a class="button" href="/docs#solo">Solo setup</a><a class="button subtle" href="?' + esc(params({...state, view: "requests"})) + '">Open Calls</a>', "list")}
    </section>
    <div class="board">
    <section class="panel">${panelHead("Daily spend", span)}
      ${providerCost != null || gatewayCost != null ? `<div class="chart-wrap"><canvas class="chart" id="timeline" role="img"
        aria-label="Daily provider and gateway spend. Use left and right arrows to inspect dates." tabindex="0"></canvas><div id="chart-tip" class="chart-tooltip" hidden></div></div>
      <div class="legend"><span><i class="key-dot"></i>Provider spend</span><span><i class="key-dot teal"></i>Gateway cost</span></div>`
        : empty("No spend for this period", "Import provider totals or route requests through LWS.", "", "chart")}
    </section>
    <section class="panel mix">${panelHead("Provider mix", "Share of imported spend")}
      ${providerCost > 0 && amounts.every((row) => row.amount >= 0) ? `<div class="ring-wrap"><canvas id="mix-chart" width="136" height="136" aria-hidden="true"></canvas><span class="ring-label"><strong>${exactUsd(providerCost)}</strong>Total billed</span></div>` : ""}
      ${amounts.length ? `<ul>${amounts.map(({provider, amount}) => `<li><i class="key-dot ${provider === "anthropic" ? "teal" : ""}"></i>
        ${providerNames[provider]}<span class="percent">${providerCost > 0 && amount >= 0 ? Math.round(amount / providerCost * 100) + "%" : "—"}</span><strong>${exactUsd(amount)}</strong></li>`).join("")}</ul>`
        : empty("No provider totals", "Imported billing will appear here.", "", "source")}
    </section>
    </div>
    <section class="panel table-panel">${panelHead("Reconciliation activity", "Recent provider billing days",
      '<a class="button subtle" href="?view=reconciliation" data-view="reconciliation">View reconciliation ' + icon("arrow", 13) + "</a>")}
      ${reportTable(visibleReports, true)}
    </section>`;
}

function reportKey(row) { return [row.provider, row.scope_id, row.day_utc].join("|"); }

function billingRevisionHref(row, before = "") {
  return "?" + esc(params({...state, view: "billing", provider: row.provider,
    billingScope: row.scope_id, billingDay: row.day_utc, billingRun: row.run_id, billingBefore: before,
    comparisonID: row.comparison_id || ""}));
}

function billingCostBasis(value) {
  return {project_cost: "Project cost", messages_post_discount_pre_credit: "Messages after discounts, before credits"}[value] || "—";
}

function ledgerCoverage(row) {
  return row.ledger_attempts == null ? "—" : `${number(row.ledger_priced_attempts)} / ${number(row.ledger_attempts)} priced`;
}

function billingIssueButtons(row) {
  const findings = [];
  if (flagged(row)) findings.push(["gap", "Investigate gap"]);
  if (row.source_difference_usd != null && row.is_current) findings.push(["source", "Compare bills"]);
  if (coverageFinding(row)) findings.push(["coverage", "Investigate coverage"]);
  if (row.ledger_priced_attempts) findings.push(["price", "Dispute price"]);
  return findings.map(([kind, label]) => `<button class="button" type="button" data-create-issue="billing_gap" data-finding="${kind}">${label}</button>`).join("");
}

function reportDetail(row, revision = false) {
  if (!row) return `<aside class="panel inspector">${empty("No day selected", "Choose a billing day to inspect its costs and evidence.")}</aside>`;
  const evidence = Object.entries(row.attempts_by_cost_status || {}).filter(([key, count]) => key !== "priced" && count > 0)
    .map(([key, count]) => number(count) + " " + (costLabels[key] || titleCase(key)).toLowerCase());
  if (row.cross_midnight_attempts) evidence.push(number(row.cross_midnight_attempts) + " crossed midnight UTC");
  if (row.list_amount_usd != null && Number(row.list_amount_usd) > Number(row.amount_usd)) evidence.push("Provider list cost " + exactUsd(row.list_amount_usd));
  evidence.push(...coverageFindings(row.coverage_check));
  if (flagged(row) && !evidence.length) evidence.push("Cause unknown");
  const importNote = revision ? "" : row.latest_status === "failed" ? "Refresh failed. Showing last saved result."
    : row.latest_status === "running" ? "Latest import is pending."
      : row.latest_run_id !== row.run_id ? "Latest refresh supplied no newer total." : "";
  const rows = [
    ["Scope", esc(row.scope_id)], ["Provider cost", exactUsd(row.amount_usd)],
    ["Revision source", esc(row.billing_source.toUpperCase())], ["Selected primary", esc(row.primary_source.toUpperCase())],
    ["Current API / CSV", exactUsd(row.api_usd) + " / " + exactUsd(row.csv_usd)],
    ["Current CSV minus API discrepancy", exactUsd(row.source_difference_usd)],
    ["File generated", utcDateTime(row.generated_at)],
    ["Cost basis", billingCostBasis(row.cost_basis)], ["LWS cost", exactUsd(row.ledger_usd)],
    ["Ledger revision", esc(row.ledger_revision || "—")], ["Unresolved calls", number(row.unresolved_attempts)],
    ["Ledger coverage", ledgerCoverage(row)], ["Unattributed LWS spend", exactUsd(row.ledger_unattributed_usd)],
    ["Provider requests", number(row.provider_requests)],
    ["Unexplained difference (provider minus LWS)", exactUsd(row.difference_usd)],
    ["Gap", row.gap_ratio == null ? "—" : (Number(row.gap_ratio) * 100).toFixed(4) + "%"],
    ["Import run", esc(row.run_id)], ["Imported at", utcDateTime(row.fetched_at)],
    ["Provider watermark", utcDateTime(row.data_refreshed_at)],
  ];
  if (row.import_start_utc && row.import_end_utc) rows.push(["Import UTC range", `${fullDay(row.import_start_utc)} to ${fullDay(row.import_end_utc)} (end exclusive)`]);
  return `<aside class="panel inspector" id="inspector" tabindex="-1">
    ${panelHead(fullDay(row.day_utc), providerNames[row.provider] || esc(row.provider))}
    <div class="detail-body"><div class="status-entry">${reportBadge(row)}</div>
    ${importNote ? `<p>${importNote}</p>` : ""}
    ${reportStatus(row) === "provisional" ? "<p>This import arrived before the day was ready for comparison.</p>" : ""}
    ${details(rows)}
    ${coverageDetails(row)}
    <h3>Evidence</h3><ul class="evidence">${evidence.length ? evidence.map((line) => `<li>${esc(line)}</li>`).join("") : "<li>No evidence recorded for this day.</li>"}</ul>
    <div class="issue-actions evidence-actions">${!revision ? `<a class="button" href="${billingRevisionHref(row)}">Revision history</a>` : ""}
    ${row.ledger_revision ? `<a class="button" href="?${esc(params({...state, view:"requests",
        provider:row.provider, start:row.day_utc, end:row.day_utc, ledger_revision:row.ledger_revision}))}">View saved calls</a>` : ""}
    ${snapshot.permissions.issue_write && !row.primary_missing ? billingIssueButtons(row) : ""}</div></div></aside>`;
}

function details(rows) {
  return '<dl class="detail">' + rows.map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("") + "</dl>";
}

function reconciliation() {
  const filters = [["all", "All days"], ["flagged", "Needs review"], ["provisional", "Provisional"], ["provider_only", "Provider only"]];
  visibleReports = (snapshot.reports || []).slice(0, MAX_REPORTS).filter((row) => state.status === "all"
    || (state.status === "flagged" ? needsReview(row) : reportStatus(row) === state.status));
  const picked = visibleReports.find((row) => reportKey(row) === selectedReport) || visibleReports[0];
  selectedReport = picked ? reportKey(picked) : null;
  const tabs = filters.map(([key, label]) => `<button class="tab" aria-pressed="${state.status === key}" data-status="${key}">${label}</button>`).join("");
  return `<div class="split"><section class="panel table-panel">
    ${panelHead("Daily records", number(visibleReports.length) + " billing days", `<button class="button" data-action="export" ${visibleReports.length ? "" : "disabled"}>${icon("download", 14)} Export CSV</button>`)}
    <div class="filter-line tabs" aria-label="Reconciliation status">${tabs}</div>
    ${reportTable(visibleReports)}
    ${(snapshot.reports || []).length > MAX_REPORTS ? '<p class="table-footer">Showing the latest 500 days or scopes. Filter by provider or shorten the date range.</p>' : ""}
    </section>${reportDetail(picked)}</div>`;
}

function billingHistory() {
  const selected = snapshot.selected_revision;
  const rows = snapshot.revisions.map((row) => `<tr${row.run_id === selected.run_id ? ' class="selected"' : ""}>
    <td><a class="row-key" href="${billingRevisionHref(row, state.billingBefore)}" ${row.run_id === selected.run_id ? 'aria-current="page"' : ""}>Run ${esc(row.run_id)}</a>
    <span class="cell-note">${esc(row.billing_source.toUpperCase())}${row.is_current ? " · Current total" : ""}</span></td>
    <td>${utcDateTime(row.fetched_at)}</td><td class="align-number number-strong">${exactUsd(row.amount_usd)}</td>
    <td class="align-number">${exactUsd(row.ledger_usd)}</td><td>${reportBadge(row)}</td></tr>`).join("");
  const saved = (snapshot.comparisons || []).map((c) => `<tr>
    <td><a class="row-key" href="${billingRevisionHref({...selected, ...c})}">Revision ${esc(c.ledger_revision)}</a></td>
    <td>${utcDateTime(c.compared_at)}</td><td>${exactUsd(c.ledger_usd)}</td><td>${exactUsd(c.difference_usd)}</td></tr>`).join("");
  const back = params({...state, view: "reconciliation"});
  const older = snapshot.next_page ? `<a class="button" href="${billingRevisionHref(selected, snapshot.next_page)}">Older imports</a>` : "";
  const newest = state.billingBefore ? `<a class="button subtle" href="${billingRevisionHref(selected)}">Newest imports</a>` : "";
  return `<div class="issue-toolbar"><a class="button subtle" href="?${esc(back)}">Back to reconciliation</a></div>
    <div class="split"><section class="panel table-panel">${panelHead("Import history", `${fullDay(selected.day_utc)} · ${esc(selected.scope_id)}`)}
      ${rows ? table([["Revision"], ["Imported at"], ["Provider cost", true], ["LWS cost", true], ["Status"]], rows)
        : empty("No older revisions", "Use Newest imports to return to the current page.", "", "source")}
      ${saved ? panelHead("Saved comparisons", "Pinned to provider import " + esc(selected.run_id)) +
        table([["Ledger"], ["Compared"], ["Recorded"], ["Difference"]], saved) : ""}
      ${older || newest ? `<div class="request-pages">${newest}${older}</div>` : ""}</section>${reportDetail(selected, true)}</div>`;
}


function capability(label) {
  return `<section class="panel">${empty(label + " requires ledger access",
    "Grant the dashboard’s Postgres role SELECT on requests (and reservations for budgets), then refresh.",
    '<a class="button" href="?view=sources" data-view="sources">Connection setup</a><a class="button subtle" href="/docs#console">Console docs</a>', "shield")}</section>`;
}

function spend() {
  if (!snapshot.permissions.ledger) return capability("Spend explorer");
  const groups = snapshot.groups || [];
  const ledger = snapshot.ledger || [];
  const cost = observedTotal(ledger, "amount_usd");
  const count = total(ledger, "requests");
  const priced = total(ledger, "priced");
  const dim = dimensions.includes(state.dimension) ? state.dimension : "customer";
  const selector = dimensions.map((key) => `<button class="tab" data-dimension="${key}" aria-pressed="${dim === key}">${esc(dimensionLabels[key] || titleCase(key))}</button>`).join("");
  const body = groups.map((group) => {
    const label = groupLabel(group.label);
    const href = callsHref({[dim]: group.label || ""});
    return `<tr><td><a class="row-key" href="${esc(href)}"><strong>${esc(label)}</strong></a>
      <span class="cell-note">Open Calls</span></td>
      <td class="align-number">${number(group.requests)}</td><td class="align-number">${number(group.priced)}</td>
      <td class="align-number number-strong">${exactUsd(group.amount_usd)}</td>
      <td class="align-number">${shareCell(group.amount_usd, cost)}</td></tr>`;
  }).join("");
  const unattributed = groups.find((row) => row.label === "unattributed");
  const tip = unattributed && cost > 0 && Number(unattributed.amount_usd) / cost > 0.1
    ? optimizeTip(`${exactUsd(unattributed.amount_usd)} is unattributed (${((Number(unattributed.amount_usd) / cost) * 100).toFixed(0)}%). Tag X-Gw-Customer and X-Gw-Feature to assign owners before cutting models.`,
      "/docs#attribution", "Attribution headers")
    : optimizeTip("Click any row to open Calls filtered to that " + (dimensionLabels[dim] || dim).toLowerCase() + ".",
      callsHref(), "Open Calls");
  return `${tip}<div class="metrics compact">${metric("Recorded cost", exactUsd(cost), "Priced usage in scope", "dollar", "violet")}
    ${metric("Calls", number(count), number(priced) + " priced", "list")}
    ${metric("Unpriced calls", number(count - priced), "Requests with no recorded cost", "alert", "orange")}</div>
    <section class="panel table-panel">${panelHead("Spend by " + (dimensionLabels[dim] || dim), "Priced spend and request counts — click a row to open Calls")}
      <div class="filter-line tabs" aria-label="Group gateway spend">${selector}</div>
      ${groups.length ? table([[dimensionLabels[dim] || titleCase(dim)], ["Calls", true], ["Priced", true], ["Cost", true], ["Share", true]], body,
        groups[0].group_count > 100 ? "Showing the top 100 groups by recorded spend." : "")
        : empty("No calls in this period", "Try another date range or provider.", "", "chart")}</section>`;
}

function investigationForm(windows) {
  return `<form id="investigation-filters" class="investigation-filters">
    <label>Previous window ends <input type="date" name="previous_end" value="${esc(state.previous_end || windows?.previous_end)}"></label>
    <label>Current window ends <input type="date" name="current_end" value="${esc(state.current_end || windows?.current_end)}"></label>
    <label>Days per window <input type="number" name="window_days" min="1" max="31" required value="${esc(state.window_days || "7")}"></label>
    <label>Group by <select name="dimension">${Object.entries(investigationGroups).map(([key, label]) =>
      `<option value="${key}" ${state.dimension === key ? "selected" : ""}>${label}</option>`).join("")}</select></label>
    ${Object.entries(filterLabels).map(([key, label]) => `<label>${label}<input name="${key}" type="text" value="${esc(state[key])}"
      placeholder="All" maxlength="${key === "model" ? 200 : 128}"></label>`).join("")}
    <div class="investigation-actions"><button class="button primary" type="submit">Compare</button>
    <button class="button subtle" type="button" data-action="reset-comparison">Reset</button></div>
  </form>`;
}

function coverage(row) {
  return `${number(row.priced)} / ${number(row.requests)} priced`;
}

function compareRequestLink(comparison, row, period) {
  const filters = {...state, view: "requests", q: "", after: "", attempt: "",
    start: comparison.windows[period + "_start"], end: comparison.windows[period + "_end"]};
  if (row.label !== null) filters[comparison.dimension] = row.label;
  return `<a class="row-key" href="?${esc(params(filters))}" aria-label="${esc(`View ${period} requests for ${row.label || "this scope"}`)}">${picoToUsd(row[period].cost)}</a>`;
}

function investigate() {
  if (!snapshot.permissions.ledger) return capability("Investigations");
  const comparison = snapshot.comparison;
  const {windows, total: summary, groups} = comparison;
  const canCreate = snapshot.permissions.issue_write && Boolean(comparison.fingerprint);
  const {previous, current} = summary;
  const windowLabel = (key) => `${fullDay(windows[key + "_start"])} – ${fullDay(windows[key + "_end"])} UTC`;
  const coverageCell = (row, period) => `<td class="align-number">${compareRequestLink(comparison, row, period)}
    <span class="cell-note">${coverage(row[period])}</span><span class="cell-note">${picoToUsd(row[period].unattributed)} unattributed</span></td>`;
  const rows = [summary, ...groups].map((row, index) => `<tr><td><strong>${esc(row.label === "unattributed" ? "Unattributed" : row.label || "Total")}</strong></td>
    ${coverageCell(row, "previous")}${coverageCell(row, "current")}<td class="align-number number-strong">${picoToUsd(row.delta)}</td>
    ${canCreate ? `<td><button class="button subtle" type="button" data-create-issue="spend_comparison" data-issue-index="${index}"
      aria-label="${esc(`Create issue for ${row.label || "this comparison"}`)}">Create issue</button></td>` : ""}</tr>`).join("");
  const exportParams = params({...state, current_end: windows.current_end, previous_end: windows.previous_end});
  const exportLink = `<a class="button" href="/api/investigation/export?${esc(exportParams)}">${icon("download", 14)} Export CSV</a>`;
  const usageKeys = Object.keys(previous).filter((key) => key.endsWith("_tokens"));
  const usageRows = usageKeys.map((key) => `<tr><td>${esc(titleCase(key))}</td>
    <td class="align-number">${number(BigInt(previous[key]))}</td><td class="align-number">${number(BigInt(current[key]))}</td></tr>`).join("");
  return `<section class="panel compare-filters">${investigationForm(windows)}</section>
    <div class="metrics">
      ${metric("Previous priced spend", picoToUsd(previous.cost), windowLabel("previous"), "calendar")}
      ${metric("Current priced spend", picoToUsd(current.cost), windowLabel("current"), "dollar", "violet")}
      ${metric("Change in priced spend", picoToUsd(summary.delta), `${coverage(previous)} previously · ${coverage(current)} currently`, "chart")}
      ${metric("Current unattributed spend", picoToUsd(current.unattributed), `${picoToUsd(previous.unattributed)} previously`, "layers", "orange")}
    </div>
    ${previous.priced !== previous.requests || current.priced !== current.requests
      ? '<p class="coverage-note">Some calls have no recorded cost. Spend totals include priced calls only.</p>' : ""}
    <section class="panel table-panel">${panelHead("What changed", "Recorded price corrections are separate from ordinary usage and rate changes.")}
    ${comparison.drivers_pico_usd ? table([["Factor"], ["Change", true]],
      Object.entries(comparison.drivers_pico_usd).map(([name, amount]) =>
        `<tr><td>${esc(titleCase(name))}</td><td class="align-number">${picoToUsd(amount)}</td></tr>`).join(""),
        "Volume uses previous unit cost. Mix includes new models and features. Usage and cache use previous rates where available. Unit prices reflect observed average rates.")
      : '<p class="table-footer">A breakdown needs complete usage and charge evidence for both windows. Narrow the filters if there are many feature and model combinations.</p>'}</section>
    <section class="panel table-panel">${panelHead("Top contributors", "Ranked by absolute change in priced spend", exportLink)}
      ${groups.length ? table([[investigationGroups[comparison.dimension] || titleCase(comparison.dimension)], ["Previous", true], ["Current", true], ["Change", true],
        ...(canCreate ? [["Issue"]] : [])], rows,
        comparison.has_more_groups ? "Showing the 100 largest contributors. Totals include all groups." : "")
        : empty("No requests in these windows", "Change the UTC windows or filters.", "", "chart")}
    </section>
    <section class="panel table-panel comparison-usage">${panelHead("Reported token usage", `${number(previous.with_usage)} requests with usage previously · ${number(current.with_usage)} currently`)}
      ${table([["Component"], ["Previous", true], ["Current", true]], usageRows,
        "Input totals include cached input. Output totals include reasoning where the provider reports it.")}</section>`;
}

function requestKey(row) { return row.attempt_id || row.request_id; }

function requestCostEvidence(row) {
  if (!row.cost_evidence) {
    if (row.cost_status !== "priced") return "";
    return "<h3>Cost breakdown</h3><p>This request has a stored price version and usage. Line-item evidence was not captured.</p>";
  }
  const lines = row.cost_evidence.charges;
  const headings = [["Component"], ["Tokens", true], ["USD / 1M", true], ["USD", true]];
  const body = lines.map((charge) => `<tr><td>${esc(titleCase(charge.component))}</td>
    <td class="align-number">${number(BigInt(charge.tokens))}</td>
    <td class="align-number">${picoToUsd(charge.rate_pico_usd_per_token, 6)}</td>
    <td class="align-number">${picoToUsd(charge.cost_pico_usd)}</td></tr>`).join("");
  return `<h3>Cost breakdown</h3>${row.cost_evidence.long_context ? "<p>Long-context rates applied.</p>" : ""}
    ${lines.length ? table(headings, body) : "<p>The provider reported zero billable tokens.</p>"}
    ${row.usage?.reasoning_tokens ? "<p>The output charge includes reasoning tokens.</p>" : ""}`;
}

function requestDetail(row) {
  if (!row) return `<aside class="panel inspector">${empty("No call selected", "Select a call to see endpoint, tokens, and dollars.", "", "list")}</aside>`;
  const day = new Date(row.started_at).toISOString().slice(0, 10);
  const link = params({...state, start: day, end: day, q: "", after: "", attempt: row.attempt_id});
  const headline = [
    ["Endpoint", esc(row.endpoint || "—")],
    ["Served model", esc(row.served_model || row.model || "—")],
    ["Provider", providerName(row.provider)],
    [row.original_pico_usd !== row.cost_pico_usd ? "Corrected cost" : "Recorded cost", picoToUsd(row.cost_pico_usd)],
    ["Tokens", tokenPair(row.usage)],
  ];
  if (row.requested_model && row.served_model && row.requested_model !== row.served_model) {
    headline.splice(2, 0, ["Requested model", esc(row.requested_model)]);
  }
  const usageRows = row.usage && Object.keys(row.usage).length
    ? Object.entries(row.usage).map(([key, value]) => [esc(titleCase(key)), number(value)])
    : null;
  const tags = [
    ["Customer", esc(row.customer)], ["Feature", esc(row.feature)], ["Team", esc(row.team)],
    ["Environment", esc(row.env)], ["Run ID", esc(row.run_id || "—")],
  ];
  const meta = [
    ["Request ID", `<span class="monospace">${esc(row.request_id)}</span>`],
    ["Attempt ID", `<span class="monospace">${esc(row.attempt_id || "—")}</span>`],
    ["Provider request ID", `<span class="monospace">${esc(row.provider_request_id || "—")}</span>`],
    ["Provider account", esc(row.provider_account || "—")], ["Gateway project", esc(row.project_id || "—")],
    ["Status", esc(titleCase(row.status))], ["HTTP status", row.http_status ?? "—"],
    ["Time to first byte", row.ttfb_us == null ? "—" : number(Math.round(row.ttfb_us / 1000)) + " ms"],
    ["Streaming", row.stream ? "Yes" : "No"], ["Service tier", esc(row.service_tier || "—")],
    ["Ledger revision", esc(row.ledger_revision || "Live")], ["Original charge", picoToUsd(row.original_pico_usd)],
    ["Price version", esc(row.price_version)],
    ["Price-book SHA-256", `<span class="monospace">${esc(row.price_sha256 || "—")}</span>`],
    ["Recorded at", utcDateTime(row.recorded_at)],
  ];
  if (row.reservation) {
    meta.push(["Reservation", `<a href="?${esc(params({...state, view: "budgets"}))}">${esc(titleCase(row.reservation.state))}</a>`]);
    meta.push(["Reserved", exactUsd(row.reservation.reserved_usd)]);
    meta.push(["Settled actual", exactUsd(row.reservation.actual_usd)]);
  }
  return `<aside class="panel inspector" id="inspector" tabindex="-1">
    ${panelHead(esc(row.model), utcDateTime(row.started_at))}
    <div class="detail-body"><div class="status-entry">${badge(costLabels[row.cost_status] || titleCase(row.cost_status), row.cost_status === "priced" ? "good" : "warn")}</div>
    <p class="call-readout">Endpoint → tokens → dollars for this LLM call.</p>
    ${details(headline)}
    ${requestCostEvidence(row)}
    <h3>Token usage</h3>${usageRows ? details(usageRows) : "<p>No usage recorded.</p>"}
    <h3>Attribution</h3>${details(tags)}
    <h3>Request metadata</h3>${details(meta)}
    <a class="button subtle" href="?${esc(link)}">Call link</a>
    <p class="optimize-note">Check the served model, price version and reported usage before drawing conclusions about this call.</p>
    </div></aside>`;
}

function requests() {
  if (!snapshot.permissions.ledger) return capability("Calls");
  visibleRequests = (snapshot.requests || []).slice(0, 100);
  const picked = visibleRequests.find((row) => requestKey(row) === selectedRequest) || visibleRequests[0];
  selectedRequest = picked ? requestKey(picked) : null;
  const body = visibleRequests.map((row, index) => `<tr${requestKey(row) === selectedRequest ? ' class="selected"' : ""}>
    <td><button class="row-key" data-request="${index}">${esc(row.request_id)}</button>
      <span class="cell-note">${esc(row.endpoint || "—")} · ${utcDateTime(row.started_at)}</span></td>
    <td>${esc(row.model)}<span class="cell-note">${esc(row.customer)} · ${tokenPair(row.usage)}</span></td>
    <td class="align-number number-strong">${picoToUsd(row.cost_pico_usd)}</td>
    <td>${badge(costLabels[row.cost_status] || titleCase(row.cost_status), row.cost_status === "priced" ? "good" : "warn")}</td></tr>`).join("");
  const form = `<form id="request-search" class="search-form">
    <label class="sr-only" for="request-query">Search calls</label>
    <input type="search" id="request-query" placeholder="Request or provider ID, customer, feature, model" value="${esc(state.q)}" maxlength="150">
    <button class="button" type="submit">${icon("search", 14)} Search</button>
    ${state.q ? '<button class="button subtle" data-action="clear-search" type="button">Clear search</button>' : ""}
    </form>`;
  const applied = Object.entries(filterLabels).filter(([key]) => state[key]).map(([key, label]) => `${label} ${state[key]}`);
  const dateRange = `${fullDay(snapshot.start)} – ${fullDay(snapshot.end)} UTC`;
  const totals = snapshot.request_totals;
  const next = snapshot.next_page ? `<a class="button" href="?${esc(params({...state, after: snapshot.next_page}))}">Next page</a>` : "";
  const first = state.after || state.attempt ? `<a class="button subtle" href="?${esc(params({...state, after: "", attempt: ""}))}">First page</a>` : "";
  const emptyActions = '<a class="button" href="/docs#solo">Solo setup</a><a class="button subtle" href="/docs#enterprise">Enterprise path</a>';
  return `${optimizeTip("Each row is one LLM call: endpoint, tokens, and dollars. Open a row to see line-item charges and tags.", "/docs#optimize", "Optimization tips")}
    <div class="split"><section class="panel table-panel">${panelHead("Calls", esc([dateRange, ...applied].join(" · ")))}
    <div class="filter-line">${form}</div>
    ${totals ? `<p class="table-footer">${coverage(totals)} · ${picoToUsd(totals.cost)} priced spend · ${picoToUsd(totals.unattributed)} unattributed</p>` : ""}
    ${visibleRequests.length ? table([["Call"], ["Model / tokens"], ["Cost", true], ["Pricing"]], body)
      : empty("No matching calls", "Try another search or date range—or route your first request through the gateway.", emptyActions, "search")}
    ${next || first ? `<div class="request-pages">${first}${next}</div>` : ""}
    </section>${requestDetail(picked)}</div>`;
}

function budgets() {
  if (!snapshot.permissions.ledger || !snapshot.permissions.reservations) return capability("Budget activity");
  const rows = (snapshot.budgets || []).slice(0, 100);
  const summary = snapshot.budget_summary || [];
  const settled = summary.find((item) => item.state === "settled");
  const pending = summary.find((item) => item.state === "pending_usage");
  const body = rows.map((row) => `<tr><td><strong>${esc(row.request_id)}</strong><span class="cell-note">${utcDateTime(row.started_at)}</span></td>
    <td>${esc((row.budget_windows || []).map((item) => item.budget_id).join(", ") || "—")}</td>
    <td>${badge(titleCase(row.state), row.state === "settled" ? "good" : "warn")}
      ${row.soft_budgets?.length ? '<span class="cell-note">' + esc(row.soft_budgets.join(", ")) + " reached soft limit</span>" : ""}</td>
    <td class="align-number">${exactUsd(row.reserved_usd)}</td><td class="align-number">${exactUsd(row.actual_usd)}</td></tr>`).join("");
  return `<div class="metrics compact">
    ${metric("Settled", exactUsd(settled?.actual_usd), number(settled?.events || 0) + " settled reservations", "dollar", "green")}
    ${metric("Pending usage", number(pending?.events || 0), (pending ? exactUsd(pending.reserved_usd) + " reserved when recorded" : "Recorded pending attempts"), "layers", "violet")}
    ${metric("Soft-limit events", number(total(summary, "soft_events")), "Recorded during this period", "alert", "orange")}
    </div><section class="panel table-panel">${panelHead("Reservation history", "Recorded settlements and usage holds from the gateway ledger")}
    ${rows.length ? table([["Request"], ["Budget"], ["State"], ["Reserved", true], ["Actual", true]], body,
    (snapshot.budgets || []).length > 100 ? "Showing the latest 100 reservation records." : "")
      : empty("No budget activity in this period", "Requests with recorded reservations appear here.", "", "shield")}</section>`;
}

function setup() {
  return `<section class="panel setup-panel">${panelHead("Connection setup")}
    <div class="setup-content">
      <p>Start with one dedicated project or workspace. Select a primary billing source after connecting the database. <a href="/docs#billing">Billing guide</a></p>
      <p>For per-call analysis, add a private usage feed or connect the optional gateway.</p>
      <p>Set <code>LWS_DASHBOARD_DATABASE_URL</code> to a read-only Postgres connection. Run imports from the reconciliation worker.</p>
      <pre>uv run --locked python -m lws.billing openai
uv run --locked python -m lws.billing anthropic</pre>
      <p>For Calls and Spend, grant <code>SELECT</code> on <code>requests</code>. Budget activity also reads <code>reservations</code>.</p>
    </div></section>`;
}

function corrections() {
  const rows = snapshot.corrections || [];
  const body = rows.map((row) => `<tr>
    <td><button class="row-key" data-correction="${esc(row.id)}">${esc(row.model)}</button>
      <span class="cell-note">${utcDateTime(row.created_at)}</span></td>
    <td>${badge(titleCase(row.status), row.status === "published" ? "good" : "warn")}</td>
    <td><a href="${issueHref({issue: row.issue_id})}">Open issue</a></td>
    <td>${esc(row.actor || "—")}</td></tr>`).join("");
  if (!snapshot.available) {
    return `<section class="panel">${empty("Corrections unavailable",
      "Grant SELECT on corrections to the dashboard role, or open this view as an administrator with finance access.",
      '<a class="button" href="?view=issues" data-view="issues">Open issues</a>', "layers")}</section>`;
  }
  return `<section class="panel table-panel" id="corrections">${panelHead("Correction drafts", "Historical rate corrections for this project")}
    <p class="empty-inline" data-finance-message role="status"></p>
    ${rows.length ? table([["Model"], ["Status"], ["Issue"], ["Author"]], body)
      : empty("No corrections", "Preview a corrected rate from a billing issue.",
        '<a class="button" href="?view=issues" data-view="issues">Open issues</a>', "layers")}
    <div data-drafts hidden></div>
    <div class="detail-body" data-preview-report></div></section>`;
}

function sources() {
  const rows = (snapshot.imports || []).slice(0, 100);
  const body = rows.map((row) => `<tr><td>${providerName(row.provider)}<span class="cell-note">${esc(row.scope_id)}</span></td>
    <td>${esc(row.source.toUpperCase())} · ${dateOnly(row.start_day_utc)} → ${dateOnly(row.end_day_utc)}<span class="cell-note">End date exclusive</span></td>
    <td>${utcDateTime(row.finished_at || row.started_at)}</td><td>${badge(titleCase(row.status), row.status === "succeeded" ? "good" : row.status === "failed" ? "alert" : "warn")}
    ${row.error_code ? `<span class="cell-note">${esc(titleCase(row.error_code))}</span>` : ""}</td></tr>`).join("");
  return `${billingSetup()}${policyPanel()}<section class="panel table-panel setup-panel">${panelHead("Import history", "Billing worker runs and their requested UTC windows")}
    ${rows.length ? table([["Provider scope"], ["Window"], ["Last update"], ["Result"]], body,
    (snapshot.imports || []).length > 100 ? "Showing the latest 100 import runs." : "")
      : empty("No import runs in this period", "Run a provider import or select a longer date range.", "", "source")}
    </section>`;
}

const renderers = {finance, overview, investigate, issues: renderIssues, corrections, reconciliation, billing: billingHistory, spend, requests, budgets, sources};

function render() {
  resizeChart?.disconnect();
  const section = $("content");
  if (snapshot?.status === "unconfigured") {
    section.innerHTML = state.view === "sources" ? setup()
      : `<section class="panel">${empty("Connect LWS to see call costs",
      "Connect the dashboard to Postgres and send a request through the gateway or import provider billing.",
      '<a class="button primary" href="?view=sources" data-view="sources">Connection setup</a><a class="button subtle" href="/docs#solo">Docs</a>', "list")}</section>`;
    return;
  }
  if (["signin", "forbidden", "missing", "invalid"].includes(snapshot?.status)) {
    const missing = {issues: "Issue unavailable", billing: "Billing revision unavailable"}[state.view] || "Request unavailable";
    const label = {signin: "Sign in to your workspace", forbidden: "Project access required", missing, invalid: "Check your filters"}[snapshot.status];
    const signinActions = snapshot.status === "signin"
      ? '<a class="button primary" href="/login">Sign in</a><a class="button" href="/signup">Create account</a>'
      : '<button class="button" data-action="reset-scope">Return to workspace</button>';
    section.innerHTML = `<section class="panel">${empty(label, esc(snapshot.detail), signinActions, "shield")}</section>
      ${state.view === "investigate" && snapshot.status === "invalid" ? `<section class="panel compare-filters">${investigationForm()}</section>` : ""}`;
    return;
  }
  if (snapshot?.status !== "ok") {
    section.innerHTML = `<section class="panel">${empty("Workspace data is unavailable", "Check the local database connection and try again.",
      '<button class="button primary" data-action="retry">Try again</button>', "alert")}</section>`;
    return;
  }
  section.innerHTML = renderers[state.view]();
  if (state.view === "overview") drawOverview();
  if (state.view === "sources") { bindBilling(); bindPolicy(); }
  if (state.view === "issues") bindCorrections();
  if (state.view === "corrections") bindCorrectionInbox();
}

function exportReport() {
  const columns = [
    ["UTC day", (row) => row.day_utc], ["Provider", (row) => row.provider], ["Scope", (row) => row.scope_id],
    ["Primary", (row) => row.primary_source], ["CSV minus API USD", (row) => row.source_difference_usd],
    ["Comparison", (row) => row.comparison_id], ["Ledger revision", (row) => row.ledger_revision],
    ["Import run", (row) => row.run_id], ["Cost basis", (row) => row.cost_basis], ["Currency", (row) => row.currency],
    ["Provider USD", (row) => row.amount_usd], ["LWS USD", (row) => row.ledger_usd],
    ["Provider minus LWS USD", (row) => row.difference_usd], ["Gap fraction", (row) => row.gap_ratio],
    ["Ledger attempts", (row) => row.ledger_attempts], ["Priced attempts", (row) => row.ledger_priced_attempts],
    ["Unattributed LWS USD", (row) => row.ledger_unattributed_usd], ["Provider requests", (row) => row.provider_requests],
    ["Independent coverage", (row) => row.coverage_status],
    ["Check ID", (row) => row.coverage_check?.id], ["Checked ledger", (row) => row.coverage_check?.checked_revision],
    ["Checked at UTC", (row) => row.coverage_check?.checked_at],
    ["Expected web calls", (row) => row.coverage_check?.expected_web],
    ["Missing web calls", (row) => row.coverage_check?.missing_web],
    ["Expected jobs", (row) => row.coverage_check?.expected_job],
    ["Missing jobs", (row) => row.coverage_check?.missing_job],
    ["Unexpected IDs", (row) => row.coverage_check?.unexpected],
    ["Extra occurrences of reported IDs", (row) => row.coverage_check?.duplicate_ids],
    ["Status", reportStatus], ["Imported at", (row) => row.fetched_at], ["Provider data through", (row) => row.data_refreshed_at],
  ];
  const quote = (value) => {
    const cell = String(value ?? "");
    const safe = /^[=+\-@\t\r\n]/.test(cell) && !/^-?\d+(?:\.\d+)?$/.test(cell) ? "'" + cell : cell;
    return '"' + safe.replace(/"/g, '""') + '"';
  };
  const csv = [columns.map(([name]) => quote(name)).join(","),
    ...visibleReports.map((row) => columns.map(([, read]) => quote(read(row))).join(","))].join("\r\n");
  const url = URL.createObjectURL(new Blob([csv + "\r\n"], {type: "text/csv;charset=utf-8"}));
  const download = document.createElement("a");
  download.href = url;
  download.download = `lws-reconciliation-${snapshot.end}.csv`;
  download.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  $("announcement").textContent = "Reconciliation CSV prepared";
}

function focusInspector() {
  const inspector = $("inspector");
  if (!inspector) return;
  inspector.focus({preventScroll: true});
  if (matchMedia("(max-width: 640px)").matches) inspector.scrollIntoView({block: "start"});
}

document.addEventListener("click", (event) => {
  const link = event.target.closest("a[href]");
  if (embedded && link?.origin === location.origin && link.pathname !== location.pathname && !link.hasAttribute("download")) {
    link.target = "_top";
  }
  const nav = event.target.closest("a[data-view]");
  if (nav && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
    event.preventDefault();
    change({view: nav.dataset.view}, true);
    return;
  }
  const button = event.target.closest("button");
  if (!button) return;
  if (button.hasAttribute("data-report")) {
    const row = visibleReports[Number(button.dataset.report)];
    if (!row) return;
    if (state.view === "overview") {
      change({view: "reconciliation"}, true);
      selectedReport = reportKey(row);
    } else {
      selectedReport = reportKey(row);
      render();
      focusInspector();
    }
  } else if (button.hasAttribute("data-request")) {
    selectedRequest = requestKey(visibleRequests[Number(button.dataset.request)]);
    render();
    focusInspector();
  } else if (button.dataset.status) {
    state.status = button.dataset.status;
    render();
    $("content").querySelector(`[data-status="${state.status}"]`)?.focus({preventScroll: true});
  } else if (button.dataset.dimension) {
    change({dimension: button.dataset.dimension});
  } else if (button.dataset.action) {
    ({
      export: exportReport,
      retry: () => load(),
      "reset-comparison": () => change({window_days: "", current_end: "", previous_end: "", dimension: "customer",
        ...Object.fromEntries(Object.keys(filterLabels).map((key) => [key, ""]))}, true),
      "reset-scope": () => change({view: "requests", workspace: "", project: "", start: "", end: ""}, true),
      "clear-search": () => change({q: ""}),
    })[button.dataset.action]?.();
  }
});

$("content").addEventListener("submit", (event) => {
  if (event.target.id === "investigation-filters") {
    event.preventDefault();
    const filters = Object.fromEntries(new FormData(event.target));
    for (const key of Object.keys(filterLabels)) filters[key] = filters[key].trim();
    change(filters, true);
    return;
  }
  if (event.target.id !== "request-search") return;
  event.preventDefault();
  selectedRequest = null;
  change({q: $("request-query").value.trim()});
});

function quickList() {
  const query = $("quick-filter").value.trim().toLowerCase();
  const matches = Object.keys(views).filter((key) => key !== "billing" && views[key][0].toLowerCase().includes(query));
  $("quick-list").innerHTML = matches.length ? matches.map((view) => navLink(view, true)).join("") : "<p>No matching views.</p>";
}

function openQuick() {
  if ($("quick-dialog").open) return;
  $("quick-filter").value = "";
  quickList();
  $("quick-dialog").showModal();
  $("quick-filter").focus();
}

$("quick-open").innerHTML = icon("command", 15);
$("quick-close").innerHTML = icon("close", 15);
$("quick-open").addEventListener("click", openQuick);
$("quick-filter").addEventListener("input", quickList);
$("quick-filter").addEventListener("keydown", (event) => {
  const first = $("quick-list").querySelector("a");
  if (event.key === "Enter" && first) {
    event.preventDefault();
    first.click();
  } else if (event.key === "ArrowDown" && first) {
    event.preventDefault();
    first.focus();
  }
});
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    if ($("quick-dialog").open) $("quick-dialog").close();
    else openQuick();
  }
});

for (const [field, glyph] of [["provider", "filter"], ["days", "calendar"]]) {
  const select = $(field);
  select.parentNode.classList.add("with-icon");
  select.insertAdjacentHTML("beforebegin", icon(glyph, 15));
}
$("provider").addEventListener("change", (event) => change({provider: event.target.value}));
$("project").addEventListener("change", async (event) => {
  const project = snapshot?.scope?.projects.find((row) => row.project_id === event.target.value);
  if (!project) return;
  try {
    await fetch("/api/session/scope", {
      method: "POST",
      cache: "no-store",
      headers: {"Content-Type": "application/json", ...csrfHeaders()},
      body: JSON.stringify({workspace_id: project.workspace_id, project_id: project.project_id}),
    });
  } catch {}
  change({workspace: project.workspace_id, project: project.project_id}, true);
});
$("days").addEventListener("change", (event) => change({days: Number(event.target.value)}));
$("refresh").innerHTML = icon("refresh", 15);
$("refresh").addEventListener("click", () => { if (!refreshing) load(true); });
$("theme").addEventListener("click", () => {
  theme = theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = theme;
  try { localStorage.setItem("lws-theme", theme); } catch {}
  appearance();
  if (!refreshing && snapshot?.status === "ok" && state.view === "overview") {
    resizeChart?.disconnect();
    drawOverview();
  }
});
window.addEventListener("popstate", () => {
  state = readState();
  selectedReport = selectedRequest = null;
  shell();
  load();
});


function cssColor(key) { return getComputedStyle(document.documentElement).getPropertyValue(key).trim(); }

function scaleCanvas(canvas, width, height) {
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  return context;
}

function dailySeries() {
  const byDay = new Map();
  for (const row of (snapshot.reports || []).slice(0, MAX_REPORTS)) {
    if (row.amount_usd != null) {
      const day = byDay.get(row.day_utc) || {};
      day.provider = (day.provider || 0) + Number(row.amount_usd);
      byDay.set(row.day_utc, day);
    }
  }
  for (const row of snapshot.ledger || []) {
    if (row.amount_usd != null) {
      const day = byDay.get(row.day) || {};
      day.ledger = (day.ledger || 0) + Number(row.amount_usd);
      byDay.set(row.day, day);
    }
  }
  const dates = [];
  for (let cursor = Date.parse(snapshot.start), end = Date.parse(snapshot.end); cursor <= end; cursor += 86400000) {
    const date = new Date(cursor).toISOString().slice(0, 10);
    dates.push({date, ...byDay.get(date)});
  }
  return dates;
}

function shortAxis(value) {
  const label = new Intl.NumberFormat("en-US", {notation: "compact", maximumFractionDigits: 1}).format(Math.abs(value));
  return (value < 0 ? "−" : "") + "$" + label.toLowerCase();
}

function paintTimeline(canvas, series, chosen) {
  const box = canvas.getBoundingClientRect();
  if (!box.width || !series.length) return;
  const width = box.width, height = box.height;
  const ctx = scaleCanvas(canvas, width, height);
  const pad = {left: 49, right: 17, top: 9, bottom: 24};
  const plotWidth = width - pad.left - pad.right, plotHeight = height - pad.top - pad.bottom;
  const values = series.flatMap((row) => [row.provider, row.ledger]).filter(Number.isFinite);
  const high = Math.max(0, ...values), low = Math.min(0, ...values);
  const magnitude = 10 ** Math.floor(Math.log10((high - low || 1) / 4));
  const step = Math.ceil((high - low || 1) / (4 * magnitude)) * magnitude;
  const top = Math.ceil(high / step) * step || step;
  const bottom = Math.floor(low / step) * step;
  const x = (index) => pad.left + (series.length === 1 ? plotWidth / 2 : index * plotWidth / (series.length - 1));
  const y = (value) => pad.top + (top - value) * plotHeight / (top - bottom);
  ctx.font = "11px " + cssColor("--font");
  ctx.lineWidth = 1;
  ctx.textBaseline = "middle";
  ctx.textAlign = "right";
  ctx.fillStyle = cssColor("--muted");
  ctx.strokeStyle = cssColor("--line");
  for (let index = 0; index <= Math.round((top - bottom) / step); index++) {
    const value = bottom + index * step;
    const level = y(value);
    ctx.beginPath();
    ctx.moveTo(pad.left, level);
    ctx.lineTo(width - pad.right, level);
    ctx.stroke();
    ctx.fillText(shortAxis(value), pad.left - 8, level);
  }

  ctx.textAlign = "center";
  const tickTarget = width < 430 ? 4 : 7;
  const tickIndexes = new Set(Array.from({length: tickTarget}, (_, index) => Math.round(index * (series.length - 1) / (tickTarget - 1))));
  tickIndexes.forEach((index) => ctx.fillText(dateOnly(series[index].date), x(index), height - 7));

  function drawSegment(points, color, fill, dashed) {
    if (points.length === 1) {
      ctx.beginPath();
      ctx.arc(...points[0], 3, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      return;
    }
    ctx.beginPath();
    ctx.moveTo(...points[0]);
    for (let index = 1; index < points.length; index++) {
      const [px, py] = points[index - 1], [nx, ny] = points[index];
      const midpoint = (px + nx) / 2;
      ctx.bezierCurveTo(midpoint, py, midpoint, ny, nx, ny);
    }
    ctx.lineWidth = dashed ? 1.7 : 2.55;
    ctx.setLineDash(dashed ? [4, 4] : []);
    ctx.strokeStyle = color;
    ctx.stroke();
    ctx.setLineDash([]);
    if (fill) {
      ctx.lineTo(points.at(-1)[0], y(0));
      ctx.lineTo(points[0][0], y(0));
      ctx.closePath();
      const gradient = ctx.createLinearGradient(0, pad.top, 0, height - pad.bottom);
      gradient.addColorStop(0, color + "42");
      gradient.addColorStop(1, color + "02");
      ctx.fillStyle = gradient;
      ctx.fill();
    }
  }

  const palette = {provider: cssColor("--accent-strong"), ledger: cssColor("--teal")};
  for (const [key, color] of Object.entries(palette)) {
    let points = [];
    for (let index = 0; index <= series.length; index++) {
      const amount = series[index]?.[key];
      if (amount != null) points.push([x(index), y(amount)]);
      else if (points.length) {
        drawSegment(points, color, key === "provider", key === "ledger");
        points = [];
      }
    }
  }

  if (chosen != null) {
    ctx.beginPath();
    ctx.setLineDash([3, 4]);
    ctx.strokeStyle = cssColor("--quiet");
    ctx.moveTo(x(chosen), pad.top);
    ctx.lineTo(x(chosen), height - pad.bottom);
    ctx.stroke();
    ctx.setLineDash([]);
    for (const [key, color] of Object.entries(palette)) {
      const value = series[chosen][key];
      if (value == null) continue;
      ctx.beginPath();
      ctx.arc(x(chosen), y(value), 4, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
    }
  }
  return {left: pad.left, width: plotWidth};
}

function paintRing(canvas, rows) {
  const width = 136, radius = 55;
  const context = scaleCanvas(canvas, width, width);
  const stops = Object.keys(providerNames).map((provider) => ({
    provider, amount: Math.max(0, total(rows.filter((row) => row.provider === provider), "amount_usd")),
  })).filter(({amount}) => amount > 0);
  const combined = total(stops, "amount");
  context.beginPath();
  context.arc(width / 2, width / 2, radius, 0, Math.PI * 2);
  context.lineWidth = 11;
  context.strokeStyle = cssColor("--low-line");
  context.stroke();
  let start = -Math.PI / 2;
  for (const {provider, amount} of stops) {
    const angle = amount / combined * Math.PI * 2;
    const gap = stops.length > 1 ? Math.min(.065, angle / 4) : 0;
    context.beginPath();
    context.arc(width / 2, width / 2, radius, start + gap, start + angle - gap);
    context.strokeStyle = cssColor(provider === "openai" ? "--accent-strong" : "--teal");
    context.lineCap = "round";
    context.stroke();
    start += angle;
  }
}

function drawOverview() {
  const canvas = $("timeline");
  if (canvas) {
    const series = dailySeries();
    let chosen = null;
    let bounds;
    const tip = $("chart-tip");
    const paint = () => { bounds = paintTimeline(canvas, series, chosen); };
    const highlight = (index, announce = false) => {
      if (index === chosen && !announce) return;
      chosen = index;
      tip.hidden = index == null;
      if (index != null) {
        const point = series[index];
        const text = fullDay(point.date) + ". Provider " + exactUsd(point.provider) + ". Gateway " + exactUsd(point.ledger);
        tip.innerHTML = `<strong>${fullDay(point.date)}</strong>Provider ${exactUsd(point.provider)}<br>Gateway ${exactUsd(point.ledger)}`;
        if (announce) $("announcement").textContent = text;
      }
      paint();
    };
    // Each render creates a new canvas. Theme changes repaint without rebinding it.
    if (!canvas.dataset.bound) {
      canvas.dataset.bound = "1";
      canvas.addEventListener("pointermove", (event) => {
        if (!bounds) return;
        const offset = event.clientX - canvas.getBoundingClientRect().left - bounds.left;
        const index = Math.round(offset / bounds.width * (series.length - 1));
        highlight(Math.max(0, Math.min(series.length - 1, index)));
      });
      canvas.addEventListener("pointerleave", () => highlight(null));
      canvas.addEventListener("blur", () => highlight(null));
      canvas.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
        event.preventDefault();
        const index = chosen == null ? 0 : chosen + (event.key === "ArrowRight" ? 1 : -1);
        highlight(Math.max(0, Math.min(series.length - 1, index)), true);
      });
    }
    resizeChart = new ResizeObserver(paint);
    resizeChart.observe(canvas);
    paint();
  }
  if ($("mix-chart")) paintRing($("mix-chart"), (snapshot.reports || []).slice(0, MAX_REPORTS));
}

initIssues();
shell();
load();

