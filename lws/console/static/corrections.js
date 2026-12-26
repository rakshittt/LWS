"use strict";

const financeOperations = new Map();

async function financeRequest(path, body) {
  const key = path + JSON.stringify(body || {});
  if (body && !financeOperations.has(key)) financeOperations.set(key, crypto.randomUUID());
  const result = await fetch("/api/" + path, body ? {
    method: "POST", cache: "no-store", body: JSON.stringify(body),
    headers: {...csrfHeaders(), "Content-Type": "application/json", "X-LWS-Finance": "1", "Idempotency-Key": financeOperations.get(key)},
  } : {cache: "no-store"});
  if (result.status < 500) financeOperations.delete(key);
  const data = await result.json();
  if (!result.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Check the correction fields.");
  return data;
}

function financeTask(panel, task) {
  const message = panel.querySelector("[data-finance-message]");
  const buttons = panel.querySelectorAll("button");
  buttons.forEach((b) => { b.disabled = true; });
  message.textContent = "Loading…";
  return task().then(() => { message.textContent = ""; }).catch((error) => {
    message.textContent = error.message;
  }).finally(() => buttons.forEach((b) => { b.disabled = false; }));
}

function policyPanel() {
  if (!snapshot.billing.approvals) return "";
  return `<section id="approval-policy" class="panel setup-panel">
    ${panelHead("Workspace settings · Correction approvals", "Applies to all projects in this workspace.")}
    <div class="setup-content"><p data-finance-message role="status"></p><div data-rule></div></div></section>`;
}

function bindPolicy() {
  const panel = $("approval-policy");
  if (!panel) return;
  const scope = {workspace: snapshot.scope.workspace_id, project: snapshot.scope.project_id};
  const path = "workspaces/" + encodeURIComponent(scope.workspace) + "/approval-policy";
  const refresh = async () => {
    const data = await financeRequest(path + "?project=" + encodeURIComponent(scope.project));
    const rule = data.policy;
    const button = (action, label) => `<button class="button" data-policy-action="${action}">${label}</button>`;
    panel.querySelector("[data-rule]").innerHTML = `<p>${badge(rule.independent ? "Two admins" : "Single admin", "violet")} · Version ${number(rule.version)}</p>
      <p>${rule.independent ? "The author submits a preview. A different administrator approves and publishes it."
        : "An administrator can publish after reviewing the preview."} Pending corrections retain the stricter rule.</p>
      ${rule.pending_disable_by ? `<p>${esc(rule.pending_disable_by)} requested single-admin approval.</p>
        ${button("approve_disable", "Approve as another admin")} ${button("cancel_disable", "Cancel request")}`
        : rule.independent ? button("request_disable", "Request single-admin approval") : button("enable", "Require two admins")}
      <details><summary>Decision history</summary>${data.history.map((row) =>
        `<p>${utcDateTime(row.happened_at)} · ${esc(row.actor)} · ${esc(titleCase(row.action))}</p>`).join("")}</details>`;
    panel.querySelectorAll("[data-policy-action]").forEach((b) => b.addEventListener("click", () => financeTask(panel, async () => {
      await financeRequest(path, {...scope, version: rule.version, action: b.dataset.policyAction});
      await refresh();
    })));
  };
  financeTask(panel, refresh);
}

function correctionPanel() {
  const day = snapshot.evidence.snapshot.billing_day;
  if (!day || !snapshot.corrections) return "";
  const components = ["input", "output", "cache_read", "cache_write_5m", "cache_write_1h", "cache_write_30m", "cache_write_12h"];
  return `<section class="panel issue-panel" id="corrections">
    ${panelHead("Historical corrections", esc(day.scope_id) + " · " + esc(providerLabel(day.provider)))}
    <div class="detail-body">
    ${snapshot.issue.status !== "open" ? "" : `<details><summary>Preview a corrected rate</summary>
      <p>Use the documented historical rate for the selected days. This does not update future prices.</p>
      <form class="issue-form" data-proposal>
        <label>Served model<input name="model" required maxlength="128"></label>
        <label>Service tier<input name="tier" required value="default"></label>
        <label>Start day · UTC<input name="start" required type="date" value="${esc(day.day_utc)}"></label>
        <label>End day · inclusive UTC<input name="end" required type="date" value="${esc(day.day_utc)}"></label>
        <label>Context<select name="context"><option value="standard">Standard</option><option value="long">Long</option></select></label>
        <label>Component<select name="component">${components.map((c) => `<option value="${c}">${esc(titleCase(c))}</option>`).join("")}</select></label>
        <label>Historical USD per million tokens<input name="rate" required inputmode="decimal"></label>
        <label>Local rate reference<input name="source" required maxlength="250"></label>
        <label>Reason<textarea name="reason" required maxlength="500"></textarea></label>
        <button class="button primary">Queue preview</button>
      </form></details>`}
      <p role="status" data-finance-message></p><div data-drafts class="issue-actions"></div>
      <div data-preview-report></div></div></section>`;
}

function previewReport(data) {
  const d = data.draft;
  const button = (action, text) => `<button class="button" data-decision="${action}">${text}</button>`;
  const ready = ["ready", "pending"].includes(d.status);
  const changed = data.days.some((item) => item.changed > 0);
  const review = ready && changed ? (d.independent ?
    (d.status === "pending" ? (!data.author ? button("approve", "Approve and publish") : "Waiting for another administrator")
      : (data.author ? button("submit", "Submit to another admin") : "Waiting for author submission")) :
    button("publish", "Publish reviewed correction")) : "";
  const charges = (evidence) => (evidence?.charges || []).map((c) =>
    `<p>${esc(titleCase(c.component))} · ${esc(c.tokens)} × ${picoToUsd(c.rate_pico_usd_per_token)} = ${picoToUsd(c.cost_pico_usd)}</p>`).join("");
  return `<p>${badge(titleCase(d.status), d.status === "published" ? "good" : "warn")} ${esc(d.model)} · ${esc(d.tier)}</p>
    ${details([["Requested by",esc(d.actor)],["Reason",esc(d.reason)],["Reference",esc(d.rate_source)],
      ["Context",d.long_context ? "Long" : "Standard"],["Rate",d.reversal_of ? "Restore previous price" : esc(d.component) + " · $" + esc(d.rate_usd_per_million) + " / million"],
      ["Approval",d.independent ? "Two admins" : "Single admin"],["Calculator",esc(d.calculator)],["Preview",esc(d.preview_digest || "Pending")]])}
    ${d.status === "queued" ? "<p>Awaiting the local preview worker.</p>" : ""}
    ${d.status === "stale" ? "<p>Inputs or access changed. Create a fresh preview.</p>" : ""}
    ${d.status === "failed" ? "<p>Check the original usage, book, component and local replay binary.</p>" : ""}
    ${data.days.map((row) => `<h3>${esc(row.day_utc)} · Ledger ${esc(row.revision_id)}</h3>
      ${details([["Original bill · run " + row.run_id, exactUsd(row.billed_usd)],["Current bill", exactUsd(row.current_bill_usd)],
        ["Recorded → proposed", exactUsd(row.ledger_usd) + " → " + exactUsd(row.proposed_usd)],
        ["Gap against original bill",exactUsd(row.difference_usd) + " → " + exactUsd(row.proposed_difference_usd)],
        ["Unattributed",exactUsd(row.ledger_unattributed_usd) + " → " + exactUsd(row.proposed_unattributed_usd)],
        ["Changed calls",number(row.changed)],["Unchanged calls",number(row.unchanged)],
        ["Unresolved calls",number(row.unresolved)]])}`).join("")}
    ${data.groups.length ? table([["Customer / feature"],["Calls"],["Before"],["After"],["Impact"]], data.groups.map(g =>
      `<tr><td>${esc(g.customer)} · ${esc(g.feature)}<span class="cell-note">${esc(g.day_utc)}</span></td>
        <td>${number(g.attempts)} ${esc(g.outcome)}</td><td>${exactUsd(g.before_usd)}</td><td>${exactUsd(g.after_usd)}</td><td>${exactUsd(g.delta_usd)}</td></tr>`).join("")) : ""}
    ${data.groups_truncated ? "<p>First 500 groups shown.</p>" : ""}
    ${data.attempts.map((row) => `<details><summary>${esc(row.attempt_id)} · ${esc(row.outcome)}</summary>
      <p>Before · ${esc(row.old_version)}</p>${charges(row.before_evidence)}
      <p>After · ${esc(row.new_version || "Unresolved")}</p>${charges(row.after_evidence)}</details>`).join("")}
    ${data.next != null ? '<button class="button" data-next-changes>Next 100 calls</button>' : ""}
    ${ready || d.status === "published" || (d.status === "stale" && d.preview_digest) ? `<div class="issue-form"><label>Rejection or reversal reason<input data-reason maxlength="500"></label>
      <div class="issue-actions">${review} ${d.status === "published" ? button("reverse","Queue reversal preview") : button("reject","Reject preview")}</div></div>` : ""}
    ${data.history.map(h => `<p>${utcDateTime(h.happened_at)} · ${esc(h.actor)} · ${esc(titleCase(h.action))} ${esc(h.detail.reason || "")}</p>`).join("")}`;
}

function bindCorrections() {
  const panel = $("corrections");
  if (!panel) return;
  const scope = {workspace:snapshot.scope.workspace_id,project:snapshot.scope.project_id};
  const issue_id = snapshot.issue.id;
  const show = async (id, offset = 0) => {
    const data = await financeRequest("corrections/" + id + "?" + new URLSearchParams({...scope,offset}));
    const area = panel.querySelector("[data-preview-report]");
    area.innerHTML = previewReport(data);
    area.querySelector("[data-next-changes]")?.addEventListener("click", () => financeTask(panel, () => show(id, data.next)));
    area.querySelectorAll("[data-decision]").forEach((b) => b.addEventListener("click", () => financeTask(panel, async () => {
      const result = await financeRequest("corrections/" + id + "/actions", {...scope,
        version:data.draft.version,digest:data.draft.preview_digest,action:b.dataset.decision,
        reason:area.querySelector("[data-reason]").value});
      await refresh(result.id);
    })));
  };
  const refresh = async (pick) => {
    const drafts = await financeRequest("corrections?" + new URLSearchParams({...scope,issue_id}));
    const list = panel.querySelector("[data-drafts]");
    list.innerHTML = drafts.map(d => `<button class="button" data-draft="${esc(d.id)}">${esc(d.model)} · ${esc(titleCase(d.status))}</button>`).join("");
    list.querySelectorAll("button").forEach(b => b.addEventListener("click", () => financeTask(panel, () => show(b.dataset.draft))));
    if (pick || drafts.length) await show(pick || drafts[0].id);
  };
  panel.querySelector("[data-proposal]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const {context, ...draft} = Object.fromEntries(new FormData(event.target));
    financeTask(panel, async () => {
      const result = await financeRequest("corrections", {...draft,...scope,issue_id,long_context:context === "long"});
      await refresh(result.id);
    });
  });
  financeTask(panel, () => refresh());
}

function bindCorrectionInbox() {
  const panel = $("corrections");
  if (!panel || !snapshot.available) return;
  const scope = {workspace: snapshot.scope.workspace_id, project: snapshot.scope.project_id};
  const show = async (id, offset = 0) => {
    const data = await financeRequest("corrections/" + id + "?" + new URLSearchParams({...scope, offset}));
    const area = panel.querySelector("[data-preview-report]");
    area.innerHTML = previewReport(data);
    area.querySelector("[data-next-changes]")?.addEventListener("click", () => financeTask(panel, () => show(id, data.next)));
    area.querySelectorAll("[data-decision]").forEach((button) => button.addEventListener("click", () => financeTask(panel, async () => {
      await financeRequest("corrections/" + id + "/actions", {...scope,
        version: data.draft.version, digest: data.draft.preview_digest, action: button.dataset.decision,
        reason: area.querySelector("[data-reason]")?.value || ""});
      await show(id);
    })));
  };
  panel.querySelectorAll("[data-correction]").forEach((button) => {
    button.addEventListener("click", () => financeTask(panel, () => show(button.dataset.correction)));
  });
}
