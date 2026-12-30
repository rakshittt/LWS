"""Passive, server-side usage reporting. No provider client or content is required."""

import asyncio
import http.client
import json
import queue
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

CHAT = "/v1/chat/completions"
RESPONSES = "/v1/responses"
MESSAGES = "/v1/messages"
TAGS = {"customer", "feature", "team", "run_id", "env"}
COUNTS = {
    CHAT: ("prompt_tokens", "completion_tokens", "total_tokens"),
    RESPONSES: ("input_tokens", "output_tokens", "total_tokens"),
    MESSAGES: ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"),
}
DETAILS = {
    "prompt_tokens_details": ("cached_tokens", "audio_tokens", "cache_write_tokens"),
    "input_tokens_details": ("cached_tokens", "audio_tokens", "cache_write_tokens"),
    "completion_tokens_details": ("reasoning_tokens", "audio_tokens"),
    "output_tokens_details": ("reasoning_tokens", "audio_tokens"),
    "cache_creation": ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"),
}


def utc():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def field(obj, name):
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def counts(obj, names):
    return {name: n for name in names if type(n := field(obj, name)) is int and 0 <= n <= 2**63-1}


def usage_fields(path, obj):
    result = counts(obj, COUNTS[path])
    for name, fields in DETAILS.items():
        if path == MESSAGES and name == "output_tokens_details":
            fields = ("thinking_tokens",)
        details = field(obj, name)
        if details is None:
            continue
        parts = counts(details, fields)
        writes = counts(field(details, "cache_write_tokens_details"), ("ttl_30m_tokens", "ttl_12h_tokens"))
        if writes:
            parts["cache_write_tokens_details"] = writes
        if parts:
            result[name] = parts
    return result


def opaque(value):
    return (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", value)
            and not value.lower().startswith("sk-"))


class Reporter:
    """One bounded queue and background thread per application process."""

    def __init__(self, origin, token, *, capacity=256, enabled=True):
        self.enabled = enabled
        self.sent = self.dropped = self.rejected = 0
        self._queue = queue.Queue(maxsize=max(1, min(capacity, 4096)))
        self._stop = threading.Event()
        if not enabled:
            return
        url = urlsplit(origin)
        if (url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1"))) or (
            not url.hostname or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment
        ):
            raise ValueError("Set a private HTTPS collector origin or a loopback HTTP origin")
        self._url, self._token = url, token
        self._thread = threading.Thread(target=self._worker, daemon=True, name="lws-reporting")
        self._thread.start()

    def attempt(self, endpoint, model, *, tags=None, stream=False, request_id=None, attempt_id=None):
        return Attempt(self, endpoint, model, tags or {}, stream, request_id, attempt_id)

    def _enqueue(self, payload):
        if not self.enabled:
            return
        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            self.dropped += 1

    def _send(self, payload):
        connection = http.client.HTTPSConnection if self._url.scheme == "https" else http.client.HTTPConnection
        conn = connection(self._url.hostname, self._url.port, timeout=1)
        try:
            conn.request("POST", "/v1/usage-events", json.dumps([payload]), {
                "Content-Type": "application/json", "Authorization": "Bearer " + self._token,
            })
            response = conn.getresponse()
            if response.status in (400, 401, 403, 413, 415, 422):
                return "rejected"
            return json.loads(response.read(128))[0] if response.status == 200 else "retry"
        finally:
            conn.close()

    def _worker(self):
        while not self._stop.is_set():
            try:
                payload = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                for attempt in range(3):
                    if attempt and self._stop.wait(0.05 * attempt):
                        self.dropped += 1
                        break
                    try:
                        outcome = self._send(payload)
                    except Exception:
                        outcome = "retry"
                    if outcome == "queued":
                        self.sent += 1
                        break
                    if outcome == "rejected":
                        self.rejected += 1
                        break
                else:
                    self.dropped += 1
            finally:
                self._queue.task_done()

    def flush(self, timeout=2.0):
        deadline = time.monotonic() + timeout
        while self._queue.unfinished_tasks:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return True

    def close(self, timeout=2.0):
        self.enabled = False
        drained = self.flush(timeout)
        self._stop.set()
        if not drained:
            while True:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
                self._queue.task_done()
                self.dropped += 1
        return drained


class Attempt:
    def __init__(self, reporter, endpoint, model, tags, stream, request_id, attempt_id=None):
        self.reporter = reporter
        self.done = not reporter.enabled or endpoint not in COUNTS
        if self.done:
            return
        if attempt_id is not None and (not isinstance(attempt_id, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt_id)):
            reporter.rejected += 1
            self.done = True
            return
        self.complete = not stream
        self.event = {
            "schema_version": 2, "attempt_id": attempt_id or uuid.uuid4().hex,
            "endpoint": endpoint, "provider": "anthropic" if endpoint == MESSAGES else "openai",
            "requested_model": model if opaque(model) else "unknown",
            "started_at": utc(), "stream": stream,
            "tags": {k: v for k in TAGS if opaque(v := field(tags, k))},
        }
        if opaque(request_id):
            self.event["request_id"] = request_id

    def observe(self, value):
        """Returns the original object. Never serialize a response or a stream chunk."""
        if self.done or not self.reporter.enabled:
            return value
        try:
            path = self.event["endpoint"]
            kind = field(value, "type")
            part = value
            if path == RESPONSES and self.event["stream"]:
                if kind not in ("response.completed", "response.incomplete", "response.failed"):
                    return value
                part = field(value, "response")
                self.complete = True
            if path == MESSAGES and self.event["stream"]:
                if kind == "message_start":
                    part = field(value, "message")
                elif kind == "message_stop":
                    self.complete = True
                    return value
                elif kind != "message_delta":
                    return value
            usage = field(part, "usage")
            for key, candidate in (("served_model", field(part, "model")), ("provider_request_id", field(part, "id")),
                                   ("service_tier", field(part, "service_tier") or field(usage, "service_tier"))):
                if opaque(candidate):
                    self.event[key] = candidate
            if usage is not None:
                self.event.setdefault("usage", {}).update(usage_fields(path, usage))
                if path == CHAT:
                    self.complete = True
            if (field(part, "tool_usage") or field(usage, "server_tool_use") or field(usage, "iterations")
                    or field(usage, "speed") not in (None, "standard")
                    or field(usage, "inference_geo") not in (None, "global")):
                self.event["unsupported_usage"] = True
        except Exception:
            self.event["unsupported_usage"] = True
        return value

    def finish(self, status="ok"):
        if self.done:
            return
        self.done = True
        if not self.complete:
            self.event.pop("usage", None)
        self.event.update(status=status, finished_at=utc())
        self.reporter._enqueue(self.event)

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        self.finish("cancelled" if isinstance(exc, (GeneratorExit, asyncio.CancelledError))
                    else "error" if exc is not None else "ok")

    def watch(self, iterable):
        status = "cancelled"
        try:
            for item in iterable:
                yield self.observe(item)
            status = "ok"
        except Exception:
            status = "error"
            raise
        finally:
            self.finish(status)

    async def watch_async(self, iterable):
        status = "cancelled"
        try:
            async for item in iterable:
                yield self.observe(item)
            status = "ok"
        except Exception:
            status = "error"
            raise
        finally:
            self.finish(status)
