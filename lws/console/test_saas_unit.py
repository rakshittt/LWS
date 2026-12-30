"""Unit tests for SaaS helpers that do not need Postgres."""

import os
import unittest
from unittest import mock

os.environ.setdefault("LWS_CREDENTIALS_KEY", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
os.environ.setdefault("LWS_SESSION_SECRET", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
os.environ.setdefault("LWS_MODE", "saas")
os.environ.setdefault("LWS_PUBLIC_API_BASE", "http://127.0.0.1:8080")
os.environ.setdefault("LWS_COOKIE_SECURE", "auto")


class CookieSecureTests(unittest.TestCase):
    def test_auth_page_preserves_multiple_response_cookies(self):
        from starlette.responses import Response
        from lws.console.auth_pages import _shell

        flash = Response()
        flash.set_cookie("first", "one")
        flash.set_cookie("second", "two")
        page = _shell("Onboarding", "", response=flash)
        self.assertEqual(page.headers.getlist("set-cookie"), flash.headers.getlist("set-cookie"))

    def test_auto_http_is_insecure(self):
        from lws.console.session_auth import cookie_secure
        with mock.patch.dict(os.environ, {"LWS_COOKIE_SECURE": "auto", "LWS_PUBLIC_API_BASE": "http://127.0.0.1:8080"}):
            self.assertFalse(cookie_secure())

    def test_auto_https_is_secure(self):
        from lws.console.session_auth import cookie_secure
        with mock.patch.dict(os.environ, {"LWS_COOKIE_SECURE": "auto", "LWS_PUBLIC_API_BASE": "https://api.example.com"}):
            self.assertTrue(cookie_secure())


class DatabaseUrlTests(unittest.TestCase):
    def test_saas_mode_reads_database_url(self):
        from lws.console.saas import saas_database_url

        with mock.patch.dict(os.environ, {"LWS_MODE": "saas", "DATABASE_URL": "postgresql://example/lws"}, clear=False):
            os.environ.pop("LWS_SAAS_DATABASE_URL", None)
            self.assertEqual(saas_database_url(), "postgresql://example/lws")

    def test_pilot_mode_falls_back_to_database_url(self):
        from lws.console.saas import saas_database_url

        with mock.patch.dict(
            os.environ,
            {"LWS_MODE": "pilot", "DATABASE_URL": "postgresql://example/lws", "LWS_SAAS_DATABASE_URL": ""},
            clear=False,
        ):
            self.assertEqual(saas_database_url(), "postgresql://example/lws")


class AuthEntryTests(unittest.TestCase):
    def test_landing_links_open_saas_forms(self):
        from starlette.requests import Request
        from lws.console.auth_pages import login_page, signup_page
        from lws.console.marketing import marketing_page

        landing_header = marketing_page("home").body.split(b"</header>", 1)[0]
        request = Request({"type": "http", "headers": []})
        with mock.patch.dict(os.environ, {"LWS_MODE": "saas"}):
            for route, handler, label in (
                (b"/login", login_page, b"Sign in"),
                (b"/signup", signup_page, b"Sign up"),
            ):
                with self.subTest(route=route):
                    self.assertIn(b'href="' + route + b'">' + label, landing_header)
                    form = handler(request)
                    self.assertEqual(form.status_code, 200)
                    self.assertIn(b'<form method="post" action="' + route + b'"', form.body)
                    self.assertIn(b'name="csrf_token"', form.body)

    def test_self_hosted_auth_explains_how_to_continue(self):
        from starlette.requests import Request
        from lws.console.auth_pages import login_page, signup_page

        request = Request({"type": "http", "headers": []})
        with mock.patch.dict(os.environ, {"LWS_MODE": "dev"}):
            for handler in (login_page, signup_page):
                with self.subTest(handler=handler.__name__):
                    page = handler(request)
                    self.assertEqual(page.status_code, 200)
                    self.assertIn(b'href="/docs#cloud"', page.body)
                    self.assertNotIn(b'<form method="post"', page.body)

    def test_pilot_onboarding_redirects_guests_to_login_and_members_to_sources(self):
        from starlette.requests import Request
        from starlette.responses import Response
        from lws.console.auth_pages import onboarding
        from lws.console.session_auth import set_session

        guest = Request({"type": "http", "headers": [], "query_string": b""})
        with mock.patch.dict(os.environ, {"LWS_MODE": "pilot"}):
            self.assertEqual(onboarding(guest).headers["location"], "/login")
            cookies = Response()
            set_session(cookies, {
                "account_id": "acct-test", "email": "fixture@example.test", "subject": "account:acct-test",
                "workspace_id": "ws-fixture", "project_id": "project-fixture",
            })
            cookie = "; ".join(value.split(";", 1)[0] for value in cookies.headers.getlist("set-cookie"))
            signed_in = Request({"type": "http", "headers": [(b"cookie", cookie.encode())], "query_string": b""})
            self.assertEqual(onboarding(signed_in).headers["location"], "/console?view=sources")

    def test_live_preview_requires_a_session_and_uses_its_project(self):
        from starlette.requests import Request
        from starlette.responses import Response
        from lws.console.dashboard import console, home, workspace_preview
        from lws.console.session_auth import set_session

        guest = Request({"type": "http", "headers": [], "query_string": b""})
        guest_demo = Request({"type": "http", "headers": [], "query_string": b"demo=1"})
        landing = Request({"type": "http", "headers": [], "query_string": b""})
        with mock.patch.dict(os.environ, {"LWS_MODE": "saas"}):
            guest_home = home(landing).body
            self.assertIn(b'src="/preview?demo=1&amp;view=finance"', guest_home)
            self.assertIn(b"Sample data", guest_home)
            self.assertIn(b"demo=1", guest_home)
            self.assertIn(b'view=sources', guest_home)
            self.assertNotIn(b"workspace=ws-fixture", guest_home)
            self.assertNotIn(b"volcanic-river.jpg", guest_home)
            for page in (console, workspace_preview):
                self.assertEqual(page(guest).headers["location"], "/login")
            self.assertEqual(workspace_preview(guest_demo).status_code, 200)
            self.assertEqual(console(guest_demo).status_code, 200)
            cookies = Response()
            set_session(cookies, {
                "account_id": "acct-test", "email": "fixture@example.test", "subject": "account:acct-test",
                "workspace_id": "ws-fixture", "project_id": "project-fixture",
            })
            cookie = "; ".join(value.split(";", 1)[0] for value in cookies.headers.getlist("set-cookie"))
            signed_in = Request({"type": "http", "headers": [(b"cookie", cookie.encode())], "query_string": b""})
            homepage = home(signed_in)
            self.assertEqual(homepage.headers["cache-control"], "no-store")
            self.assertIn(b'src="/preview?view=finance&amp;workspace=ws-fixture&amp;project=project-fixture"', homepage.body)
            preview = workspace_preview(signed_in)
            self.assertEqual(preview.status_code, 200)
            self.assertIn("frame-ancestors 'self'", preview.headers["content-security-policy"])


class CryptoTests(unittest.TestCase):
    def test_round_trip(self):
        from lws.console.crypto_box import decrypt_secret, encrypt_secret, password_hash, password_verify
        blob = encrypt_secret("sk-test-abcdefghijklmnopqrstuvwxyz")
        self.assertEqual(decrypt_secret(blob), "sk-test-abcdefghijklmnopqrstuvwxyz")
        encoded = password_hash("long-enough-password")
        self.assertTrue(password_verify("long-enough-password", encoded))
        self.assertFalse(password_verify("wrong-password", encoded))


class CacheBustTests(unittest.TestCase):
    def test_noop_without_redis(self):
        from lws.console import cache_bust
        with mock.patch.dict(os.environ, {"GW_REDIS_URL": ""}, clear=False):
            cache_bust.bust_provider("proj", "openai")
            cache_bust.bust_gateway_key("a" * 64)


class MailerTests(unittest.TestCase):
    def test_console_driver_never_prints_credentials(self):
        from lws.console import mailer
        with mock.patch.dict(os.environ, {"LWS_MAIL_DRIVER": "console", "LWS_CONSOLE_BASE": "http://127.0.0.1:8090"}):
            with self.assertLogs(mailer.logger, "INFO") as logs, mock.patch("builtins.print") as output:
                mailer.send_verify("a@example.com", "private-code")
                mailer.send_reset("a@example.com", "private-code")
            output.assert_not_called()
            self.assertNotIn("private-code", str(logs.output))
            self.assertNotIn("a@example.com", str(logs.output))


if __name__ == "__main__":
    unittest.main()
