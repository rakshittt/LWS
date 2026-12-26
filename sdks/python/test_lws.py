import asyncio
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from .lws import CHAT, MESSAGES, RESPONSES, Reporter

ROOT = Path(__file__).resolve().parents[2]
CASES = (
    (CHAT, "openai/chat-cached", "gpt-5.4-mini"),
    (RESPONSES, "openai/responses-reasoning", "gpt-5.4-mini"),
    (MESSAGES, "anthropic/mixed-cache", "claude-haiku-5-5"),
)


def chunks(path, response):
    if path == CHAT:
        return [{"choices": [{"delta": "secret-marker"}]}, response]
    if path == RESPONSES:
        return [{"type": "response.output_text.delta", "delta": "secret-marker"},
                {"type": "response.completed", "response": response}]
    return [{"type": "message_start", "message": response | {"usage": response["usage"] | {"output_tokens": 0}}},
            {"type": "message_delta", "usage": {"output_tokens": response["usage"]["output_tokens"]}},
            {"type": "message_stop"}]


class ReporterTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.reporter = Reporter("http://127.0.0.1:1", "local-fixture")
        self.addCleanup(self.reporter.close)
        self.reporter._send = lambda event: self.sent.append(event) or "queued"

    def test_strict_local_record(self):
        from .import_records import project
        row = {"attempt_id": "a" * 32, "requested_model": "model", "endpoint": CHAT,
               "started_at": "2026-01-01T00:00:00Z", "finished_at": "2026-01-01T00:00:01Z",
               "status": "ok", "stream": False, "usage": {"prompt_tokens": 0, "completion_tokens": 1}}
        self.assertEqual(project(json.dumps(row)), row)
        for patch in ({"prompt": "secret-marker"}, {"usage": {"extra": "secret-marker"}},
                      {"tags": {"env": "a@b.com"}}, {"provider": "override"}, {"cost_pico_usd": 7}):
            with self.assertRaises(ValueError):
                project(json.dumps(row | patch))

    def test_independent_attempt_id(self):
        reply = {"model": "m", "usage": {"input_tokens": 2, "output_tokens": 1}}
        for identifier in ("f" * 32, "private-marker"):
            with self.reporter.attempt(RESPONSES, "m", attempt_id=identifier) as call:
                self.assertIs(call.observe(reply), reply)
        self.assertTrue(self.reporter.flush())
        self.assertEqual([row["attempt_id"] for row in self.sent], ["f" * 32])
        self.assertEqual(self.reporter.rejected, 1)

    def test_passive_callbacks(self):
        async def collect(attempt, sequence):
            async def source():
                for chunk in sequence:
                    yield chunk
            return [item async for item in attempt.watch_async(source())]

        for path, name, model in CASES:
            usage = json.loads((ROOT / f"testdata/{name}-usage.json").read_text())
            reply = {"model": model, "usage": usage, "output": "secret-marker"}
            with self.reporter.attempt(path, model, tags={"customer": "acct", "prompt": "secret-marker"}) as call:
                self.assertIs(call.observe(reply), reply)
            stream = chunks(path, reply)
            for async_mode in (False, True):
                call = self.reporter.attempt(path, model, stream=True)
                result = asyncio.run(collect(call, stream)) if async_mode else list(call.watch(stream))
                self.assertTrue(all(a is b for a, b in zip(stream, result, strict=True)))
            self.assertTrue(self.reporter.flush())
            for event in self.sent[-3:]:
                self.assertEqual(event["served_model"], model)
                self.assertEqual(event["usage"].get("output_tokens", event["usage"].get("completion_tokens")),
                                 usage.get("output_tokens", usage.get("completion_tokens")))
                self.assertEqual(event["status"], "ok")
        self.assertEqual(len({event["attempt_id"] for event in self.sent}), 9)
        self.assertNotIn("secret-marker", json.dumps(self.sent))

    def test_failure_cancel_fallback_and_missing(self):
        with self.assertRaisesRegex(RuntimeError, "provider error"):
            with self.reporter.attempt(CHAT, "a", request_id="job"):
                raise RuntimeError("provider error")
        stream = self.reporter.attempt(MESSAGES, "b", request_id="job", stream=True).watch(
            [{"type": "message_start", "message": {"usage": {"output_tokens": 1}}}])
        next(stream)
        stream.close()
        with self.reporter.attempt(RESPONSES, "c", request_id="job") as call:
            call.observe({"model": "fallback", "usage": None})
        with self.reporter.attempt(RESPONSES, "d") as call:
            call.observe({"tool_usage": {"web": 2}})
        self.assertTrue(self.reporter.flush())
        self.assertEqual([event["status"] for event in self.sent], ["error", "cancelled", "ok", "ok"])
        self.assertTrue(all("usage" not in event for event in self.sent))
        self.assertTrue(self.sent[3]["unsupported_usage"])
        self.assertEqual(self.sent[2]["served_model"], "fallback")

    def test_queue_and_retry_never_repeat_inference(self):
        blocked = threading.Event()
        entered = threading.Event()
        reporter = Reporter("http://127.0.0.1:1", "fixture", capacity=1)
        self.addCleanup(reporter.close)
        def unavailable(event):
            entered.set()
            blocked.wait(1)
            raise ConnectionError()
        with patch.object(reporter, "_send", side_effect=unavailable) as send:
            reporter.attempt(CHAT, "a").finish()
            self.assertTrue(entered.wait(1))
            reporter.attempt(CHAT, "a").finish()
            reporter.attempt(CHAT, "a").finish()
            self.assertFalse(reporter.flush(0))
            blocked.set()
            self.assertTrue(reporter.flush())
            self.assertEqual((reporter.dropped, send.call_count), (3, 6))
        disabled = Reporter("", "", enabled=False)
        disabled.attempt(CHAT, "a").finish()
        self.assertTrue(disabled.close(0))
