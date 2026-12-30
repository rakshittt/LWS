"use strict";

const issuedTokens = new Map();

function rememberToken(feedId, token) {
  issuedTokens.set(feedId, token);
  try { sessionStorage.setItem("lws-feed-" + feedId, token); } catch (_) {}
}

function recalledToken(feedId) {
  if (issuedTokens.has(feedId)) return issuedTokens.get(feedId);
  try { return sessionStorage.getItem("lws-feed-" + feedId) || ""; } catch (_) { return ""; }
}

function collectorOrigin() {
  return snapshot.billing?.collector_origin || "";
}

function sdkOrigin() {
  return location.origin;
}

function snippetBlock(title, code) {
  return `<div class="snippet">
    <div class="snippet-head"><strong>${esc(title)}</strong>
      <button type="button" class="button subtle" data-copy>Copy</button></div>
    <pre><code>${esc(code)}</code></pre>
    <p class="cell-note" data-copy-status role="status"></p>
  </div>`;
}

function pythonSnippet(origin, token) {
  return `import os
from urllib.request import urlretrieve

urlretrieve("${sdkOrigin()}/sdk/python/lws.py", "lws.py")
from lws import Reporter, RESPONSES

reporter = Reporter(os.environ["LWS_COLLECTOR_ORIGIN"], os.environ["LWS_FEED_TOKEN"])
with reporter.attempt(RESPONSES, model, tags={"feature": "summary", "customer": "acct_42"}) as attempt:
    result = attempt.observe(client.responses.create(model=model, input=user_input))

# Set these on the application server:
# LWS_COLLECTOR_ORIGIN=${origin}
# LWS_FEED_TOKEN=${token || "<feed-token>"}`;
}

function typescriptSnippet(origin, token) {
  return `import { writeFile } from "node:fs/promises";

const sdk = await fetch("${sdkOrigin()}/sdk/typescript/lws.ts").then((response) => response.text());
await writeFile("lws.ts", sdk);
const { Reporter, RESPONSES } = await import("./lws.ts");

const reporter = new Reporter(process.env.LWS_COLLECTOR_ORIGIN!, process.env.LWS_FEED_TOKEN!);
const attempt = reporter.attempt(RESPONSES, model, {tags: {feature: "summary", customer: "acct_42"}});
const result = await attempt.run(() => client.responses.create({model, input: userInput}));

// Set these on the application server:
// LWS_COLLECTOR_ORIGIN=${origin}
// LWS_FEED_TOKEN=${token || "<feed-token>"}`;
}

function recordsSnippet(origin, token) {
  return `# Save both Python files in the same directory.
# curl -fsS ${sdkOrigin()}/sdk/python/lws.py -o lws.py
# curl -fsS ${sdkOrigin()}/sdk/python/import_records.py -o import_records.py
# export LWS_COLLECTOR_ORIGIN=${origin}
# export LWS_FEED_TOKEN=${token || "<feed-token>"}
python3 import_records.py < usage.jsonl`;
}

function curlSnippet(origin, token) {
  return `ATTEMPT=$(openssl rand -hex 16)
NOW=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
curl -fsS "${origin}/v1/usage-events" \\
  -H "Authorization: Bearer ${token || "$LWS_FEED_TOKEN"}" \\
  -H "Content-Type: application/json" \\
  -d "[{\\"schema_version\\":2,\\"attempt_id\\":\\"$ATTEMPT\\",\\"provider\\":\\"openai\\",\\"endpoint\\":\\"/v1/responses\\",\\"requested_model\\":\\"gpt-5.4-mini\\",\\"served_model\\":\\"gpt-5.4-mini\\",\\"started_at\\":\\"$NOW\\",\\"finished_at\\":\\"$NOW\\",\\"stream\\":false,\\"status\\":\\"ok\\",\\"tags\\":{\\"customer\\":\\"acct_42\\",\\"feature\\":\\"summary\\"},\\"usage\\":{\\"input_tokens\\":75,\\"output_tokens\\":118,\\"total_tokens\\":193}}]"`;
}

function connectApp(canManage) {
  const origin = collectorOrigin();
  const sources = snapshot.billing?.sources || [];
  if (!snapshot.billing?.reporting_enabled) {
    return `<section class="panel setup-panel">${panelHead("2. Connect your app", "Optional usage reporting")}
      <div class="setup-content"><p>Reporting is not enabled yet. Billing imports still work. After a collector origin is configured, this page will issue a feed token. Any language that can POST JSON can then report usage.</p>
      <p><a href="/docs#reporting">Read the reporting guide</a></p></div></section>`;
  }
  const options = sources.map((source) =>
    `<option value="${esc(source.provider)}|${esc(source.scope_id)}">${esc(providerNames[source.provider] || source.provider)} · ${esc(source.scope_id)}</option>`
  ).join("");
  const latest = [...issuedTokens.keys()].at(-1) || snapshot.feeds?.find((feed) => recalledToken(feed.id))?.id;
  const token = latest ? recalledToken(latest) : "";
  return `<section class="panel setup-panel">${panelHead("2. Connect your app", "Keep calling the provider directly. The feed token identifies this workspace.")}
    <div class="setup-content">
      <p>Collector origin <code>${esc(origin)}</code>. The feed token maps usage to this dashboard. Download the SDK from <a href="/sdk/python/lws.py">Python</a> or <a href="/sdk/typescript/lws.ts">TypeScript</a>, or POST the same JSON from any language. See the <a href="/docs#languages">language examples</a>.</p>
      ${canManage && sources.length ? `<form class="issue-form billing-form" data-create-feed>
        <label>Provider scope<select name="scope" required>${options}</select></label>
        <label>Feed kind<select name="kind"><option value="sdk">SDK callbacks</option><option value="records">Records export</option></select></label>
        <button class="button" type="submit">Create feed token</button>
        <span role="status"></span>
      </form>` : "<p>A workspace administrator creates the feed after a billing scope is connected.</p>"}
      ${token ? `<p>Copy this token now. LWS stores only a digest. Rotate the feed if the token is lost.</p>
        ${snippetBlock("Feed token", token)}` : ""}
      ${snippetBlock("Any language · curl", curlSnippet(origin, token))}
      ${snippetBlock("Python · Responses", pythonSnippet(origin, token))}
      ${snippetBlock("TypeScript · Responses", typescriptSnippet(origin, token))}
      ${snippetBlock("Records export", recordsSnippet(origin, token))}
      <p>Use opaque IDs for <code>customer</code>, <code>feature</code>, <code>team</code>, <code>run_id</code> and <code>env</code>. Never send prompts, responses, keys or personal data.</p>
    </div></section>`;
}

function feedHealth(feeds, canManage) {
  if (!feeds.length) return "<p>No call feeds configured. Provider-only reporting is available.</p>";
  const rows = feeds.map((feed, index) => `<tr>
    <td>${esc(feed.id)} · ${esc(feed.kind)}<span class="cell-note">${esc(feed.scope_id)}</span></td>
    <td>${badge(feed.active ? "Accounting" : "Preview", feed.active ? "good" : "")}
      ${feed.scheduled_at ? `<span class="cell-note">Starts ${utcDateTime(feed.scheduled_at)}</span>` : ""}</td>
    <td>${utcDateTime(feed.last_receipt)}</td>
    <td>${number(feed.recorded)} / ${number(feed.previews)}</td>
    <td>${number(feed.delayed)} / ${number(feed.unpriced)}</td>
    <td>${number(feed.duplicates)} / ${number(feed.rejected)} / ${number(feed.conflicts)}</td>
    <td>${canManage && snapshot.billing?.reporting_enabled ? `<button type="button" class="button subtle" data-rotate="${esc(feed.id)}">Rotate token</button>` : ""}
      ${canManage && !feed.scheduled_at ? `<form class="issue-form" data-feed="${index}">
      <label>Start in UTC<input type="datetime-local" required></label>
      <button class="button">Schedule activation</button><span role="status"></span></form>` : ""}</td>
  </tr>`).join("");
  return `<h3>${snapshot.billing.pilot ? "Application feeds" : "Local call feeds"}</h3>
    <p>Counts are cumulative. Delays exceed five minutes. Coverage remains unverified without an independent call manifest. A cutover assigns calls by start time. The first partial day is excluded from reconciliation.</p>
    ${table([["Feed"], ["Mode"], ["Last receipt"], ["Recorded / preview"], ["Late / unpriced"],
      ["Duplicates / rejected / conflicts"], ["Activation"]], rows)}`;
}

async function copyFrom(button) {
  const block = button.closest(".snippet");
  const text = block.querySelector("code").textContent;
  const status = block.querySelector("[data-copy-status]");
  try {
    await navigator.clipboard.writeText(text);
    status.textContent = "Copied.";
  } catch (_) {
    status.textContent = "Copy failed. Select the snippet and copy it manually.";
  }
}

function bindFeeds() {
  document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", () => copyFrom(button));
  });
  const create = document.querySelector("[data-create-feed]");
  if (create) {
    create.addEventListener("submit", async (event) => {
      event.preventDefault();
      const status = create.querySelector("[role=status]");
      const [provider, scope_id] = create.elements.scope.value.split("|");
      create.querySelector("button").disabled = true;
      try {
        const created = await billingPost("", {
          workspace: snapshot.scope.workspace_id, project: snapshot.scope.project_id,
          provider, scope_id, kind: create.elements.kind.value,
        }, false, "/api/feeds");
        rememberToken(created.id, created.token);
        if (create.isConnected) await load(true);
      } catch (error) {
        status.textContent = error.message;
      } finally {
        create.querySelector("button").disabled = false;
      }
    });
  }
  document.querySelectorAll("[data-rotate]").forEach((button) => {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const rotated = await billingPost(encodeURIComponent(button.dataset.rotate) + "/rotate", {
          workspace: snapshot.scope.workspace_id, project: snapshot.scope.project_id,
        }, false, "/api/feeds/");
        rememberToken(rotated.id, rotated.token);
        await load(true);
      } catch (error) {
        button.insertAdjacentHTML("afterend", `<span class="cell-note">${esc(error.message)}</span>`);
      } finally {
        button.disabled = false;
      }
    });
  });
  document.querySelectorAll("[data-feed]").forEach((form) => {
    const feed = snapshot.feeds[Number(form.dataset.feed)];
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = form.querySelector("button");
      button.disabled = true;
      try {
        await billingPost(encodeURIComponent(feed.id) + "/activate", {
          project: feed.project_id, workspace: snapshot.scope.workspace_id,
          effective_at: form.querySelector("input").value + ":00Z",
        }, false, "/api/feeds/");
        if (form.isConnected) await load(true);
      } catch (error) {
        form.querySelector("[role=status]").textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
  });
}
