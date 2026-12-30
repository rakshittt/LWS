"""Unit tests for hosted feed helpers, create/rotate APIs, and SDK routes."""

from contextlib import contextmanager
import json
import os
import unittest
from unittest import mock

os.environ.setdefault("LWS_CREDENTIALS_KEY", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
os.environ.setdefault("LWS_SESSION_SECRET", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
os.environ.setdefault("LWS_MODE", "pilot")
os.environ.setdefault("LWS_COOKIE_SECURE", "auto")


class FakeCursor:
    def __init__(self):
        self.feeds = {}
        self.scopes = {("project-fixture", "openai", "proj_fixture")}
        self._row = None

    def execute(self, sql, params=()):
        text = " ".join(sql.split())
        if "FROM console_billing_scopes" in text:
            project, provider, scope_id = params
            self._row = (1,) if (project, provider, scope_id) in self.scopes else None
        elif text.startswith("INSERT INTO reporting_feeds"):
            feed_id, project, provider, scope_id, kind, digest = params
            if feed_id in self.feeds:
                self._row = None
            else:
                self.feeds[feed_id] = {
                    "id": feed_id, "project_id": project, "provider": provider,
                    "scope_id": scope_id, "kind": kind, "token_sha256": digest,
                }
                self._row = {k: self.feeds[feed_id][k] for k in ("id", "project_id", "provider", "scope_id", "kind")}
        elif "SELECT provider, scope_id, kind FROM reporting_feeds" in text:
            project, feed_id = params
            feed = self.feeds.get(feed_id)
            self._row = None if not feed or feed["project_id"] != project else {
                "provider": feed["provider"], "scope_id": feed["scope_id"], "kind": feed["kind"],
            }
        elif text.startswith("UPDATE reporting_feeds SET token_sha256"):
            digest, project, feed_id = params
            feed = self.feeds.get(feed_id)
            if not feed or feed["project_id"] != project:
                self._row = None
            else:
                feed["token_sha256"] = digest
                self._row = {k: feed[k] for k in ("id", "project_id", "provider", "scope_id", "kind")}
        else:
            raise AssertionError(text)
        return self

    def fetchone(self):
        return self._row


def admin_request():
    from starlette.requests import Request

    return Request({
        "type": "http", "method": "POST", "headers": [
            (b"x-lws-billing", b"1"), (b"sec-fetch-site", b"same-origin"),
        ], "query_string": b"",
    })


class FeedHelperTests(unittest.TestCase):
    def test_token_digest_is_sha256_hex(self):
        from lws.console.feeds import new_feed_token, token_digest

        token = new_feed_token()
        digest = token_digest(token)
        self.assertGreaterEqual(len(token), 32)
        self.assertEqual(len(digest), 64)
        self.assertEqual(digest, token_digest(token))
        self.assertNotEqual(digest, token)

    def test_reporting_setup_disabled_without_origin(self):
        from lws.console.feeds import reporting_setup

        with mock.patch.dict(os.environ, {"LWS_COLLECTOR_ORIGIN": ""}, clear=False):
            setup = reporting_setup()
        self.assertFalse(setup["reporting_enabled"])
        self.assertEqual(setup["sdk"]["python"], "/sdk/python/lws.py")

    def test_reporting_setup_strips_origin(self):
        from lws.console.feeds import reporting_setup

        with mock.patch.dict(os.environ, {"LWS_COLLECTOR_ORIGIN": "https://collector.example/"}, clear=False):
            setup = reporting_setup()
        self.assertTrue(setup["reporting_enabled"])
        self.assertEqual(setup["collector_origin"], "https://collector.example")


class FeedApiTests(unittest.TestCase):
    def setUp(self):
        self.cursor = FakeCursor()

        @contextmanager
        def scoped(request, workspace, project, writable=False, billing=False):
            yield self.cursor, {"project_id": project, "role": "admin"}, "account:fixture"

        self.scoped = scoped

    def test_create_requires_collector_origin(self):
        from fastapi import HTTPException
        from lws.console.feeds import FeedCreate, create_feed

        body = FeedCreate(workspace="ws-fixture", project="project-fixture",
                          provider="openai", scope_id="proj_fixture")
        with mock.patch.dict(os.environ, {"LWS_COLLECTOR_ORIGIN": ""}, clear=False):
            with self.assertRaises(HTTPException) as raised:
                create_feed(admin_request(), body)
        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(raised.exception.detail, "Reporting is not enabled yet")

    def test_create_and_rotate_return_raw_token_once(self):
        from lws.console.feeds import FeedCreate, FeedRotate, create_feed, rotate_feed, token_digest

        body = FeedCreate(workspace="ws-fixture", project="project-fixture",
                          provider="openai", scope_id="proj_fixture", feed_id="sdk01")
        with mock.patch.dict(os.environ, {"LWS_COLLECTOR_ORIGIN": "https://collector.example"}, clear=False), \
                mock.patch("lws.console.feeds.scoped_cursor", self.scoped):
            created = json.loads(create_feed(admin_request(), body).body)
            rotated = json.loads(rotate_feed(admin_request(), "sdk01", FeedRotate(
                workspace="ws-fixture", project="project-fixture")).body)
        self.assertEqual(created["id"], "sdk01")
        self.assertGreaterEqual(len(created["token"]), 32)
        self.assertEqual(self.cursor.feeds["sdk01"]["token_sha256"], token_digest(rotated["token"]))
        self.assertNotEqual(created["token"], rotated["token"])
        self.assertNotIn(created["token"], self.cursor.feeds["sdk01"]["token_sha256"])
        self.assertEqual(created["collector_origin"], "https://collector.example")


class SdkRouteTests(unittest.TestCase):
    def test_sdk_files_are_downloadable(self):
        from lws.console.dashboard import sdk_file

        python = sdk_file("python/lws.py")
        records = sdk_file("python/import_records.py")
        typescript = sdk_file("typescript/lws.ts")
        self.assertEqual(python.status_code, 200)
        self.assertIn(b"class Reporter", python.body)
        self.assertIn(b"from lws import", records.body)
        self.assertNotIn(b"from .lws import", records.body)
        self.assertIn(b"export class Reporter", typescript.body)

    def test_unknown_sdk_file_is_rejected(self):
        from fastapi import HTTPException
        from lws.console.dashboard import sdk_file

        with self.assertRaises(HTTPException) as raised:
            sdk_file("python/secret.py")
        self.assertEqual(raised.exception.status_code, 404)


class HostedDocsTests(unittest.TestCase):
    def test_pilot_docs_point_at_hosted_sdks(self):
        from lws.console.marketing import marketing_page

        with mock.patch.dict(os.environ, {"LWS_MODE": "pilot"}):
            page = marketing_page("docs")
        self.assertIn(b"/sdk/python/lws.py", page.body)
        self.assertIn(b"/sdk/typescript/lws.ts", page.body)
        self.assertNotIn(b"from sdks.python.lws import", page.body)
        self.assertNotIn(b"Get a reporting URL, separate feed token and signed SDK from your operator", page.body)

    def test_pilot_docs_explain_token_http_and_languages(self):
        from lws.console.marketing import marketing_page

        with mock.patch.dict(os.environ, {"LWS_MODE": "pilot"}):
            page = marketing_page("docs")
        body = page.body
        self.assertIn(b"feed token", body)
        self.assertIn(b"workspace dashboard", body)
        self.assertIn(b"/v1/usage-events", body)
        self.assertIn(b"schema_version", body)
        self.assertIn(b"id=\"docs-lang\"", body)
        for language in (b"curl", b"Python", b"Node.js", b"Java", b"Go", b"C#", b"PHP", b"Ruby", b"Kotlin", b"Swift"):
            self.assertIn(language, body)
        self.assertIn(b"Any language that can send HTTPS JSON", body)
        self.assertNotIn(b"only Python and TypeScript", body)


if __name__ == "__main__":
    unittest.main()
