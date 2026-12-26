"use strict";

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
    <td>${canManage && !feed.scheduled_at ? `<form class="issue-form" data-feed="${index}">
      <label>Start in UTC<input type="datetime-local" required></label>
      <button class="button">Schedule activation</button><span role="status"></span></form>` : ""}</td>
  </tr>`).join("");
  return `<h3>${snapshot.billing.pilot ? "Application feeds" : "Local call feeds"}</h3>
    <p>Counts are cumulative. Delays exceed five minutes. Coverage remains unverified without an independent call manifest. A cutover assigns calls by start time. The first partial day is excluded from reconciliation.</p>
    ${table([["Feed"], ["Mode"], ["Last receipt"], ["Recorded / preview"], ["Late / unpriced"],
      ["Duplicates / rejected / conflicts"], ["Activation"]], rows)}`;
}

function bindFeeds() {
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
