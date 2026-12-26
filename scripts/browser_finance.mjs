import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import {chromium} from "playwright-core";

const [, , port, run, day, mode] = process.argv;
const base = "http://127.0.0.1:" + port;
const browser = await chromium.launch({channel: "chrome", headless: true});
try {
  const page = await browser.newPage({viewport: {width: 1280, height: 850}});
  const errors = [];
  let actor = "fixture-user";
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/*", route => {
    if (new URL(route.request().url()).origin !== base) return route.abort();
    if (mode === "hosted") return route.continue();
    return route.continue({headers: {
      ...route.request().headers(),
      "x-lws-proxy-token": "test-only-identity-proxy-credential-32",
      "x-lws-subject": actor,
    }});
  });
  page.setDefaultTimeout(10000);
  const registerAdmin = async () => {
    await page.context().clearCookies();
    await page.goto(base + "/signup");
    await page.locator("[name=email]").fill(actor + "@example.test");
    await page.locator("[name=password]").fill("synthetic-test-password");
    await page.locator("[name=invite]").fill(actor + "-fixture-invitation-32-characters");
    await page.locator("[action='/signup'] button").click();
    await page.waitForURL("**/onboarding");
  };
  if (mode === "hosted") await registerAdmin();
  const checkWidth = async () => assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.goto(base + "/console?view=finance");
  await page.getByText("Provider billed").waitFor();
  await page.getByText("Costliest API paths").waitFor();
  await page.getByText("Models by use case").waitFor();
  await page.locator("section").filter({hasText: "Costliest API paths"}).locator("a.row-key").first().click();
  await page.getByText("Endpoint, token usage, and recorded dollars").waitFor();
  await page.goto(base + "/console?view=finance");
  await page.setViewportSize({width: 390, height: 840});
  await checkWidth();
  await page.setViewportSize({width: 1280, height: 850});
  await page.locator('nav a[data-view="corrections"]').click();
  await page.getByText("Correction drafts").waitFor();
  await page.goto(base + "/console?view=reconciliation&provider=openai");
  await page.getByRole("columnheader", {name: "Difference"}).waitFor();
  await page.getByRole("columnheader", {name: "Coverage"}).waitFor();
  await page.goto(base + "/console?view=sources");
  const enable = page.getByText("Require two admins");
  await enable.focus();
  await page.keyboard.press("Enter");
  await page.getByText("Request single-admin approval").waitFor();
  const report = base + "/console?view=billing&provider=openai&scope_id=proj_fixture&day=" + day + "&run_id=" + run;
  await page.goto(report);
  await page.getByText("Dispute price").click();
  await page.getByText("Save issue").click();
  await page.getByText("Preview a corrected rate").click();
  const form = page.locator("[data-proposal]");
  for (const [name, value] of Object.entries({
    model: "fixture-eligible", rate: "4400", source: "contract-2", reason: "Historical rate dispute",
  })) await form.locator(`[name=${name}]`).fill(value);
  await form.getByText("Queue preview").click();
  const draft = page.locator("[data-draft]").first();
  await draft.waitFor();
  for (let i = 0; i < 25 && !await page.locator("[data-decision=submit]").isVisible(); i++) {
    await page.waitForTimeout(200);
    await draft.click();
  }
  await page.setViewportSize({width: 390, height: 840});
  await checkWidth();
  await page.getByText("Submit to another admin").click();
  await page.getByText("Waiting for another administrator").waitFor();
  assert.equal(await page.locator("[data-decision=approve]").count(), 0);
  actor = "second-admin";
  if (mode === "hosted") {
    const savedIssue = page.url();
    await registerAdmin();
    await page.goto(savedIssue);
  } else {
    await page.reload();
  }
  await page.getByText("Approve and publish").click();
  await page.getByText("Queue reversal preview").waitFor();
  await page.goto(report);
  await page.locator("#inspector").getByText("$990.00", {exact: true}).waitFor();
  const csv = await page.evaluate(async day => {
    const response = await fetch("/api/investigation/export?window_days=1&current_end=" + day);
    if (!response.ok) throw new Error("export failed");
    return response.text();
  }, day);
  assert.match(csv, /990000000000000/);
  const denied = await page.evaluate(async () => (await fetch("/api/console?project=foreign")).status);
  assert.equal(denied, 403);
  await page.getByText("Revision 1", {exact: true}).click();
  await page.locator("#inspector").getByText("$950.00", {exact: true}).waitFor();
  await page.getByText("View saved calls").click();
  await page.getByText(/priced spend/).waitFor();
  assert.equal(new URL(page.url()).searchParams.has("run_id"), false, "billing run leaked into call filters");
  assert.match(await page.locator(".table-footer").first().innerText(), /950/);
  await checkWidth();
  // Price-only revisions preserve the check. A 1% gap still needs attention.
  await page.goto(base + "/console?view=reconciliation&provider=openai");
  await page.getByRole("button", {name: "Needs review"}).click();
  const inspector = page.locator("#inspector");
  await inspector.getByText("Within 2%", {exact: true}).waitFor();
  await inspector.getByText("1 missing background job", {exact: true}).waitFor();
  await checkWidth();
  const download = page.waitForEvent("download");
  await page.locator("[data-action=export]").click();
  const file = await readFile(await (await download).path(), "utf8");
  const [head, ...lines] = file.trim().split("\r\n").map(line => line.slice(1,-1).split('","'));
  const checked = lines.find(row => row[head.indexOf("UTC day")] === day);
  assert.equal(checked[head.indexOf("Independent coverage")], "mismatch");
  assert.equal(checked[head.indexOf("Missing jobs")], "1");
  const checkId = checked[head.indexOf("Check ID")];
  assert.match(checkId, /^[1-9][0-9]*$/);
  assert.ok(!file.includes("4".repeat(32)));
  await inspector.getByText("Independent coverage · Check " + checkId, {exact: true}).waitFor();
  assert.equal(checked[head.indexOf("Checked ledger")], "1");
  assert.equal(Number(checked[head.indexOf("LWS USD")]), 990);
  await inspector.getByText("Investigate coverage").click();
  await page.getByText("Save issue").click();
  await page.getByText("Jobs matched", {exact: true}).waitFor();
  await checkWidth();
  const issueDownload = page.waitForEvent("download");
  await page.getByText("Export evidence").click();
  const issueJSON = await readFile(await (await issueDownload).path(), "utf8");
  assert.ok(!issueJSON.includes("4".repeat(32)));
  const evidence = JSON.parse(issueJSON).evidence.snapshot;
  assert.equal(evidence.finding, "coverage");
  assert.equal(evidence.billing_day.coverage_check.id, checkId);
  assert.equal(evidence.billing_day.coverage_check.missing_job, 1);
  assert.equal(Number(evidence.billing_day.ledger_usd), 990);
  console.log("PASS independent coverage alert within 2%, CSV, saved issue evidence and redaction");
  assert.deepEqual(errors, []);
  console.log("PASS keyboard policy, two admins, 390px, $990 report and CSV, $950 pinned calls, foreign project denied");
} finally {
  await browser.close();
}
