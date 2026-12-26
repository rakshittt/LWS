import unittest
from datetime import datetime, timezone
from decimal import Decimal

from lws.db import ROOT
from .cost_files import MAX_BYTES, parse_cost_file
from .providers import ImportErrorCode
from .worker import BillingScope

NOW = datetime(2026, 11, 25, tzinfo=timezone.utc)
OPENAI = BillingScope("openai", "proj_fixture")
ANTHROPIC = BillingScope("anthropic", "wrkspc_fixture")


class CostFileTests(unittest.TestCase):
    def test_exact_usd_and_freshness(self):
        for scope in (OPENAI, ANTHROPIC):
            raw = (ROOT / "testdata/billing" / f"{scope.provider}.csv").read_bytes()
            parsed = parse_cost_file(raw, scope, NOW)
            self.assertEqual(parsed.summary()["total_usd"], Decimal(1040))
            self.assertTrue(parsed.summary()["days"][0]["ready"])
            generated = parsed.generated.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
            for timestamp in (b"", b"2026-11-19T23:59:59Z"):
                early = parse_cost_file(raw.replace(generated, timestamp), scope, NOW)
                self.assertFalse(early.summary()["days"][0]["ready"])
            if scope == ANTHROPIC:
                partial = raw.replace(b",2026-11-19T00:00:00Z\n", b",\n")
                self.assertFalse(parse_cost_file(partial, scope, NOW).summary()["days"][0]["ready"])
        tiny = raw.replace(b"1040.00", b"-0.00000000000001")
        self.assertEqual(parse_cost_file(tiny, ANTHROPIC, NOW).summary()["total_usd"], Decimal("-1e-14"))

    def test_malformed_or_incomparable(self):
        raw = (ROOT / "testdata/billing/openai.csv").read_bytes()
        bad = [b"", b"x" * (MAX_BYTES + 1), b"\xff", raw + raw.splitlines()[1]]
        bad += [raw.replace(a, b) for a, b in [
            (b"provider,", b"provider,provider,"), (b"amount_usd", b"prompt"), (b"USD", b"EUR"),
            (b"proj_fixture", b"proj_foreign"), (b"project_cost", b"list_cost"),
            (b"18T00", b"18T01"), (b"19T00", b"20T00"), (b"20T00", b"28T00"),
            (b"1040.00", b"=secret-marker"), (b"1040.00", b"1e2"), (b"1040.00", b"NaN"),
        ]]
        for candidate in bad:
            with self.assertRaises(ImportErrorCode) as error:
                parse_cost_file(candidate, OPENAI, NOW)
            self.assertNotIn("secret-marker", str(error.exception))
