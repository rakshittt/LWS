import {readFileSync} from "node:fs";
import {test} from "node:test";
import assert from "node:assert/strict";
import {CHAT, MESSAGES, RESPONSES, Reporter} from "./lws.ts";

async function* sequence(items) { yield* items; }

test("independent manifest IDs and malformed reporting metadata", async t => {
  const ids = [];
  t.mock.method(globalThis, "fetch", async (_, init) => {
    ids.push(JSON.parse(init.body)[0].attempt_id);
    return Response.json(["queued"]);
  });
  const reporter = new Reporter("http://127.0.0.1:1", "fixture");
  const reply = {model: "m", usage: {input_tokens: 2, output_tokens: 1}};
  for (const attemptID of ["f".repeat(32), "private-marker"]) {
    assert.equal(await reporter.attempt(RESPONSES, "m", {attemptID}).run(async () => reply), reply);
  }
  assert.equal(await reporter.close(), true);
  assert.equal(reporter.rejected, 1);
  assert.deepEqual(ids, ["f".repeat(32)]);
});

test("metadata from exact results and ordered chunks", async (t) => {
  const delivered = [];
  t.mock.method(globalThis, "fetch", async (_, init) => {
    delivered.push(JSON.parse(init.body)[0]);
    return Response.json(["queued"]);
  });
  const reporter = new Reporter("http://127.0.0.1:1", "fixture");
  for (const [path, fixture, model] of [
    [CHAT, "openai/chat-cached", "gpt-5.4-mini"], [RESPONSES, "openai/responses-reasoning", "gpt-5.4-mini"],
    [MESSAGES, "anthropic/mixed-cache", "claude-haiku-5-5"],
  ]) {
    const usage = JSON.parse(readFileSync(new URL("../../testdata/" + fixture + "-usage.json", import.meta.url)));
    const reply = {model, usage, output: "secret-marker"};
    const attempt = reporter.attempt(path, model, {tags: {feature: "write", prompt: "secret-marker"}});
    assert.equal(await attempt.run(async () => reply), reply);
    const chunks = path === CHAT ? [{choices: ["secret-marker"]}, reply]
      : path === RESPONSES ? [{type: "response.output_text.delta", delta: "secret-marker"}, {type: "response.completed", response: reply}]
      : [{type: "message_start", message: {...reply, usage: {...usage, output_tokens: 0}}},
         {type: "message_delta", usage: {output_tokens: usage.output_tokens}}, {type: "message_stop"}];
    const actual = [];
    for await (const item of reporter.attempt(path, model, {stream: true}).watch(sequence(chunks))) actual.push(item);
    assert.equal(actual.length, chunks.length);
    chunks.forEach((chunk, i) => assert.equal(actual[i], chunk));
    assert.equal(await reporter.flush(), true);
    assert.deepEqual(delivered.at(-1).usage, delivered.at(-2).usage);
    assert.equal(delivered.at(-1).served_model, model);
    assert.equal(delivered.at(-1).usage.output_tokens ?? delivered.at(-1).usage.completion_tokens,
      usage.output_tokens ?? usage.completion_tokens);
  }
  assert.equal(new Set(delivered.map(item => item.attempt_id)).size, 6);
  assert.doesNotMatch(JSON.stringify(delivered), /secret-marker/);
  await reporter.close();
});

test("errors, fallback, partial streams and hidden usage", async (t) => {
  const delivered = [];
  t.mock.method(globalThis, "fetch", async (_, init) => {
    delivered.push(JSON.parse(init.body)[0]);
    return Response.json(["queued"]);
  });
  const reporter = new Reporter("http://127.0.0.1:1", "fixture");
  const error = new Error("provider error");
  await assert.rejects(reporter.attempt(CHAT, "a").run(async () => { throw error; }), (e) => e === error);
  const cancelled = reporter.attempt(MESSAGES, "b", {stream: true});
  for await (const _ of cancelled.watch(sequence([{type: "message_start", message: {usage: {output_tokens: 1}}}]))) break;
  await reporter.attempt(RESPONSES, "c").run(async () => ({model: "fallback", tool_usage: {web: 2}}));
  assert.equal(await reporter.close(), true);
  assert.deepEqual(delivered.map(e => e.status), ["error", "cancelled", "ok"]);
  assert.ok(delivered.every(e => !e.usage));
  assert.equal(delivered[2].unsupported_usage, true);
  assert.equal(delivered[2].served_model, "fallback");
});

test("backpressure, disabled mode and retries leave calls alone", async (t) => {
  let calls = 0;
  const send = t.mock.method(globalThis, "fetch", async () => { throw new Error("offline"); });
  const reporter = new Reporter("http://127.0.0.1:1", "fixture", {capacity: 1});
  const disabled = new Reporter("", "", {enabled: false});
  for (const source of [reporter, reporter, disabled]) {
    const result = await source.attempt(CHAT, "a").run(async () => { calls++; return 42; });
    assert.equal(result, 42);
  }
  assert.equal(await reporter.flush(0), false);
  assert.equal(await reporter.close(), true);
  assert.deepEqual([calls, reporter.dropped, send.mock.callCount()], [3, 2, 3]);
});
