"use strict";

function billingSetup() {
  const {sources, selections, can_manage} = snapshot.billing;
  const cards = sources.map((source, i) => {
    if (state.provider !== "all" && state.provider !== source.provider) return "";
    const history = selections.filter((item) => item.provider === source.provider && item.scope_id === source.scope_id);
    return `<article class="panel setup-panel" data-source-index="${i}">
      ${panelHead(providerNames[source.provider], esc(source.scope_id), badge(source.primary_source.toUpperCase() + " primary", "good"))}
      <div class="setup-content">
        <p>Last successful API sync · ${utcDateTime(source.api_success)} &nbsp; CSV · ${utcDateTime(source.csv_success)}</p>
        ${can_manage ? `<form class="issue-form billing-form" data-policy>
          <label>Primary source<select name="source"><option value="api">API sync</option>
            <option value="csv" ${source.primary_source === "csv" ? "selected" : ""}>CSV file</option></select></label>
          <label>Effective from (UTC)<input type="date" name="effective" required value="${esc(source.effective_from || snapshot.start)}"></label>
          <button class="button" type="submit">Save primary source</button>
        </form>
        <p>The selection applies from that date until the next selection. If the primary is missing, the bill stays unavailable. API sync runs on the configured schedule.</p>
        <form class="issue-form billing-form" data-import>
          <label>Daily cost file<input type="file" name="costs" required accept=".csv,text/csv"></label>
          <button class="button" type="submit">Preview CSV</button>
        </form>
        <div data-preview></div>
        <p data-message role="status"></p>` : "<p>Billing settings are read-only. Changes require a workspace administrator and a configured billing connection.</p>"}
        ${history.length ? `<details><summary>Source decisions</summary>${history.map((d) =>
          `<p>${d.source.toUpperCase()} from ${esc(d.effective_from)} UTC · saved ${utcDateTime(d.selected_at)}</p>`).join("")}</details>` : ""}
      </div></article>`;
  }).join("");
  return `<section class="panel setup-panel">${panelHead("1. Connect billing", "Choose a dedicated project or workspace. Only the selected source counts toward spend.")}
    <div class="setup-content"><p>Use your scheduled API sync or upload a normalized USD file. Check the <a href="/docs#billing">CSV format</a> first. No provider keys are required for files.</p>
    ${!cards ? "<p>Ask your administrator to connect a dedicated provider billing scope.</p>" : ""}</div></section>
    ${cards}
    ${connectApp(can_manage)}
    <section class="panel setup-panel">${panelHead("3. Verify receipts, then activate")}
      <div class="setup-content"><p>Stop here for a provider-only report. After the first preview receipts arrive, schedule a future UTC activation.
        <a href="?view=reconciliation" data-view="reconciliation">View reconciliation</a></p>
        ${feedHealth(snapshot.feeds || [], can_manage)}</div>
    </section>`;
}

async function billingPost(path, body, isFile = false, base = "/api/billing/") {
  const response = await fetch(base + path, {
    method: "POST", headers: {...csrfHeaders(), "Content-Type": isFile ? "text/csv" : "application/json", "X-LWS-Billing": "1"},
    body: isFile ? body : JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail.replaceAll("_", " ") : "Check the billing settings.");
  return result;
}

function bindBilling() {
  bindFeeds();
  document.querySelectorAll("[data-source-index]").forEach((card) => {
    const policy = card.querySelector("[data-policy]");
    if (!policy) return;
    const source = snapshot.billing.sources[Number(card.dataset.sourceIndex)];
    const target = {workspace: snapshot.scope.workspace_id, project: snapshot.scope.project_id,
      provider: source.provider, scope_id: source.scope_id};
    const query = new URLSearchParams(target);
    const upload = card.querySelector("[data-import]");
    const preview = card.querySelector("[data-preview]");
    const message = card.querySelector("[data-message]");
    const action = async (work) => {
      const fields = card.querySelectorAll("input, select, button");
      fields.forEach((field) => { field.disabled = true; });
      message.textContent = "Checking billing data…";
      try {
        await work();
      } catch (error) {
        message.textContent = error.message;
      } finally {
        fields.forEach((field) => { field.disabled = false; });
      }
    };
    policy.addEventListener("submit", (event) => {
      event.preventDefault();
      action(async () => {
        await billingPost("sources", {...target, version: source.version, source: policy.elements.source.value,
          effective_from: policy.elements.effective.value});
        if (card.isConnected) await load(true);
      });
    });
    upload.addEventListener("change", () => { preview.replaceChildren(); message.textContent = ""; });
    upload.addEventListener("submit", (event) => {
      event.preventDefault();
      preview.replaceChildren();
      const file = upload.elements.costs.files[0];
      action(async () => {
        if (!file || file.size > 65536) throw new Error("Select a CSV up to 64 KiB.");
        const data = await billingPost("imports/preview?" + query, file, true);
        const days = data.days.map((day) => `<tr><td>${esc(day.day)}</td><td>${exactUsd(day.amount_usd)}</td>
          <td>${day.ready ? "Ready" : "Provisional · needs fresh evidence from " + esc(day.earliest_refresh.slice(0, 10)) + " UTC"}</td></tr>`).join("");
        preview.innerHTML = `<p>${exactUsd(data.total_usd)} · ${billingCostBasis(data.cost_basis)} · ${esc(data.scope_id)}</p>
          <p>Generated ${utcDateTime(data.generated_at)} · Provider through ${utcDateTime(data.data_refreshed_at)}</p>
          ${table([["UTC day"], ["USD"], ["Comparison"]], days)}
          <p>Only the listed days and this scope will be imported. The primary selection stays unchanged.</p>
          <button type="button" class="button primary">Confirm import</button>`;
        message.textContent = "Preview only. No file has been saved.";
        preview.querySelector("button").addEventListener("click", () => action(async () => {
          const saved = await billingPost("imports/" + data.preview_id + "/confirm?" + query, file, true);
          if (card.isConnected) {
            await load(true);
            $("announcement").textContent = saved.duplicate ? "File already imported." : "Billing file imported.";
          }
        }));
      });
    });
  });
}
