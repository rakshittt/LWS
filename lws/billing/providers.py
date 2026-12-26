"""Read scoped daily costs from the providers' organization billing APIs."""

import http.client
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_PAGES = 64
DAY = timedelta(days=1)
ANTHROPIC_VERSION = "2026-10-21"
ANTHROPIC_ANALYTICS_BETA = "analytics-usage-cost-2026-08-24"


class ImportErrorCode(Exception):
    """A fixed diagnostic that can be logged without exposing provider bodies."""


@dataclass(frozen=True)
class DaySlice:
    start: date
    end: date

    def __post_init__(self):
        if not 1 <= (self.end - self.start).days <= 31:
            raise ValueError("import range must be between 1 and 31 UTC days")

    def days(self):
        for offset in range((self.end - self.start).days):
            yield self.start + timedelta(days=offset)

    def check_bucket(self, start, end):
        day = start.date()
        if not (
            self.start <= day < self.end
            and start == midnight(day)
            and end == start + DAY
        ):
            raise ImportErrorCode("invalid_day_bucket")
        return day


@dataclass(frozen=True)
class DailyCost:
    amount_usd: Decimal
    list_amount_usd: Decimal | None = None
    request_count: int | None = None


@dataclass(frozen=True)
class CostReport:
    days: dict[date, DailyCost]
    data_refreshed_at: datetime | None = None


def midnight(day):
    return datetime.combine(day, time.min, tzinfo=timezone.utc)


def utc_timestamp(value):
    if not isinstance(value, str):
        raise ImportErrorCode("invalid_timestamp")
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() != timedelta(0):
        raise ImportErrorCode("invalid_timestamp")
    return timestamp


def unix_timestamp(value):
    if type(value) is not int:
        raise ImportErrorCode("invalid_timestamp")
    return datetime.fromtimestamp(value, tz=timezone.utc)


def read_usd(amount, value_field, *, cents=False):
    currency = amount["currency"]
    if not isinstance(currency, str) or currency.upper() != "USD":
        raise ImportErrorCode("unsupported_currency")
    raw = amount[value_field]
    expected = (str,) if cents else (int, Decimal)
    if type(raw) not in expected:
        raise ImportErrorCode("invalid_amount")
    number = Decimal(raw)
    if not number.is_finite() or number.adjusted() > 31 or number.as_tuple().exponent < -64:
        raise ImportErrorCode("invalid_amount")
    if cents:
        # Adjust the exponent directly to preserve all provider digits.
        sign, digits, exponent = number.as_tuple()
        return Decimal((sign, digits, exponent - 2))
    return number


class BillingHTTP:
    def get(self, host, path, headers, params=()):
        query = urlencode(params)
        target = f"{path}?{query}" if query else path
        # http.client does not follow redirects or forward Auth to another origin.
        connection = self.connect(host)
        try:
            connection.request("GET", target, headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                raise ImportErrorCode(f"provider_http_{response.status}")
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ImportErrorCode("provider_response_too_large")
            result = json.loads(body, parse_float=Decimal)
        except (OSError, http.client.HTTPException):
            raise ImportErrorCode("provider_transport_error") from None
        except (ValueError, InvalidOperation):
            raise ImportErrorCode("invalid_provider_response") from None
        finally:
            connection.close()
        if not isinstance(result, dict):
            raise ImportErrorCode("invalid_provider_response")
        return result

    def connect(self, host):
        return http.client.HTTPSConnection(host, timeout=15)


def page_rows(http, host, path, headers, params):
    seen = set()
    for _ in range(MAX_PAGES):
        page = http.get(host, path, headers, params)
        rows = page.get("data")
        has_more = page.get("has_more")
        cursor = page.get("next_page")
        if not isinstance(rows, list) or type(has_more) is not bool:
            raise ImportErrorCode("invalid_pagination")
        if has_more:
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise ImportErrorCode("invalid_pagination")
            seen.add(cursor)
        elif cursor is not None:
            raise ImportErrorCode("invalid_pagination")
        yield page, rows
        if not has_more:
            return
        params = [(key, value) for key, value in params if key != "page"]
        params.append(("page", cursor))
    raise ImportErrorCode("pagination_limit")


def read_openai(http, scope_id, headers, days):
    host = "api.openai.com"
    project = http.get(host, f"/v1/organization/projects/{scope_id}", headers)
    if project.get("id") != scope_id:
        raise ImportErrorCode("scope_unverified")

    params = [
        ("start_time", int(midnight(days.start).timestamp())),
        ("end_time", int(midnight(days.end).timestamp())),
        ("bucket_width", "1d"),
        ("project_ids", scope_id),
        ("group_by", "project_id"),
    ]
    costs = {}
    seen = set()
    for _, rows in page_rows(http, host, "/v1/organization/costs", headers, params):
        for row in rows:
            day = days.check_bucket(unix_timestamp(row["start_time"]), unix_timestamp(row["end_time"]))
            results = row["results"]
            if day in seen or not isinstance(results, list) or len(results) > 1:
                raise ImportErrorCode("invalid_day_bucket")
            seen.add(day)
            if results:
                result = results[0]
                if result["project_id"] != scope_id:
                    raise ImportErrorCode("scope_unverified")
                costs[day] = DailyCost(read_usd(result["amount"], "value"))
    return CostReport(costs)


def read_anthropic(http, scope_id, headers, days):
    host = "api.anthropic.com"
    headers = headers | {"anthropic-version": ANTHROPIC_VERSION}
    workspace = http.get(host, f"/v1/organizations/workspaces/{scope_id}", headers)
    if workspace.get("id") != scope_id:
        raise ImportErrorCode("scope_unverified")

    headers = headers | {"anthropic-beta": ANTHROPIC_ANALYTICS_BETA}
    params = [
        ("starting_at", f"{days.start}T00:00:00Z"),
        ("ending_at", f"{days.end}T00:00:00Z"),
        ("time_bucket_width", "1d"),
        ("workspace_ids[]", scope_id),
        ("products[]", "messages_api"),
        ("group_by[]", "workspace_id"),
        ("group_by[]", "product"),
    ]
    costs = {}
    watermarks = set()
    for page, rows in page_rows(http, host, "/v1/organizations/analytics/cost", headers, params):
        refreshed_at = page["data_refreshed_at"]
        if refreshed_at is None and rows:
            raise ImportErrorCode("invalid_provider_response")
        watermarks.add(utc_timestamp(refreshed_at) if refreshed_at is not None else None)
        for row in rows:
            day = days.check_bucket(utc_timestamp(row["starting_at"]), utc_timestamp(row["ending_at"]))
            if day in costs:
                raise ImportErrorCode("invalid_day_bucket")
            group = row["group"]
            if group["workspace_id"] != scope_id or group["product"] != "messages_api":
                raise ImportErrorCode("scope_unverified")
            cost = row["cost"]
            request_count = cost.get("requests")
            if request_count is not None and (type(request_count) is not int or not 0 <= request_count < 2**63):
                raise ImportErrorCode("invalid_request_count")
            costs[day] = DailyCost(
                read_usd(cost, "amount", cents=True),
                read_usd(cost, "list_amount", cents=True),
                request_count,
            )
    if len(watermarks) != 1:
        raise ImportErrorCode("provider_snapshot_changed")
    return CostReport(costs, watermarks.pop())
