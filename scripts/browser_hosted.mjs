import assert from "node:assert/strict";
import {chromium} from "playwright-core";

const origin = "http://127.0.0.1:" + process.argv[2];
const browser = await chromium.launch({channel: "chrome", headless: true});
try {
  const page = await browser.newPage({viewport: {width: 390, height: 840}});
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", response => {
    if (response.status() >= 500) errors.push(new URL(response.url()).pathname + " failed");
  });
  await page.route("**/*", route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
  const visit = path => page.goto(origin + path);
  // Chromium sends Secure cookies to loopback. Use the browser's own cookie jar.
  const request = async (url, options) => {
    const {status, data} = await page.evaluate(async ({url, options}) => {
      const result = await fetch(url, options);
      return {status:result.status, data:await result.json().catch(() => null)};
    }, {url, options});
    return {status: () => status, json: () => data};
  };
  const api = {
    get: url => request(url, {}),
    post: (url, {headers, data, form}) => request(url, {
      method:"POST", headers: {...headers,"Content-Type":form ? "application/x-www-form-urlencoded" : "application/json"},
      body:form ? new URLSearchParams(form).toString() : JSON.stringify(data)
    })
  };
  const identity = async (role, code) => {
    await visit("/signup");
    await page.locator("[name=email]").fill(role + "@example.test");
    await page.locator("[name=password]").fill("synthetic-test-password");
    await page.locator("[name=invite]").fill(code || role + "-synthetic-fixture-only-32-characters");
    await page.locator("[action='/signup'] button").click();
  };
  assert.equal((await page.request.get(origin + "/readyz")).status(), 204);
  await visit("/docs");
  await page.getByText("Connect calls when ready").waitFor();
  await visit("/security");
  await page.getByText("What leaves your application").waitFor();
  assert.equal((await page.request.get(origin + "/api/console?demo=1")).status(), 401);
  await visit("/console?demo=1");
  await page.waitForURL("**/login");
  await identity("admin", "invalid-invite");
  await page.getByRole("alert").waitFor();
  await identity("admin");
  await page.waitForURL("**/onboarding");
  assert.equal(await page.locator("input[name=api_key]").count(), 0);
  await page.getByRole("link", {name:"Provider imports"}).click();
  await page.waitForURL("**/console?view=sources");
  const cookies = await page.context().cookies();
  assert.ok(cookies.some(c => c.httpOnly && c.secure));
  const csrf = cookies.find(c => c.name === "lws_csrf").value;
  const policy = "/api/workspaces/first/approval-policy";
  const change = {workspace:"first", project:"team01", version:1, action:"enable"};
  const headers = {"X-LWS-Finance":"1","Idempotency-Key":crypto.randomUUID()};
  assert.equal((await api.post(origin + policy, {headers, data:change})).status(), 403);
  assert.equal((await api.get(origin + "/api/console?workspace=second&project=team02")).status(), 403);
  assert.equal((await api.post(origin + "/onboarding/connect", {form:{csrf_token:csrf}})).status(), 404);
  await page.getByText("Require two admins").click();
  await page.getByText("Request single-admin approval").waitFor();
  await page.locator("[name=costs]").setInputFiles("testdata/billing/openai.csv");
  await page.getByText("Preview CSV").click();
  const confirmed = page.waitForResponse(r => r.url().includes("/confirm?"));
  await page.getByText("Confirm import").click();
  assert.equal((await confirmed).status(), 200);
  await page.getByText("Billing file imported.", {exact:true}).waitFor({state:"attached"});
  const start = new Date(Date.now() + 3600000).toISOString().slice(0,16);
  await page.locator("[data-feed] input").fill(start);
  const activation = page.waitForResponse(r => r.url().includes("/api/feeds/sdk01/activate"));
  await page.getByText("Schedule activation").click();
  assert.equal((await activation).status(), 200);
  const report = await api.get(origin + "/api/console?view=reconciliation&start=2026-11-18&end=2026-11-18");
  const row = (await report.json()).reports[0];
  assert.equal(Number(row.amount_usd), 1000);
  assert.equal(Number(row.source_difference_usd), 40);
  await page.context().clearCookies();
  await identity("admin");
  await page.getByRole("alert").waitFor();
  await visit("/login");
  await page.locator("[name=email]").fill("admin@example.test");
  await page.locator("[name=password]").fill("synthetic-test-password");
  await page.locator("form[action='/login'] button").click();
  await page.waitForURL("**/console?view=finance");
  await page.context().clearCookies();
  await identity("viewer");
  await page.waitForURL("**/onboarding");
  assert.equal(await page.locator("input[name=api_key]").count(), 0);
  await page.getByRole("link", {name:"Provider imports"}).click();
  await page.waitForURL("**/console?view=sources");
  const viewerCSRF = (await page.context().cookies()).find(c => c.name === "lws_csrf").value;
  assert.equal((await api.post(origin + policy, {headers:{...headers, "X-CSRF-Token":viewerCSRF},data:change})).status(),403);
  await page.getByText(/Billing settings are read-only/).waitFor();
  assert.equal(await page.locator("[data-import]").count(),0);
  assert.deepEqual(errors, []);
  console.log("PASS hosted invitations, billing sync + CSV, feed activation, approvals, access isolation and CSRF");
} finally {
  await browser.close();
}
