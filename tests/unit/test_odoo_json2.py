"""Transport behaviour of the JSON-2 adapter, with httpx.MockTransport (no Odoo needed)."""

import json
from collections.abc import Callable
from datetime import date

import httpx
import pytest

from safe_odoo_mcp.adapters.odoo_json2 import OdooJson2Gateway
from safe_odoo_mcp.domain.models import (
    ERPAuthenticationError,
    ERPError,
    ERPNotFoundError,
    ERPPermissionError,
    ERPUnavailableError,
    UnsupportedVersionError,
)

API_KEY = "secret-key-123"
SENSITIVE_BODY = "customer Jane Doe jane@example.com"

type Handler = Callable[[httpx.Request], httpx.Response]


def _gateway(handler: Handler) -> OdooJson2Gateway:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OdooJson2Gateway(url="http://odoo.test/", db="demo", api_key=API_KEY, client=client)


def _partner_rows(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200, json=[{"id": 7, "name": "Azure Interior", "email": False, "city": "Fremont"}]
    )


def test_search_partners_calls_json2_with_bearer_database_and_named_args() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _partner_rows(request)

    partners = _gateway(handler).search_partners("azure", limit=5)

    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "http://odoo.test/json/2/res.partner/search_read"
    assert request.headers["Authorization"] == f"bearer {API_KEY}"
    assert request.headers["X-Odoo-Database"] == "demo"
    body = json.loads(request.content)
    assert body["domain"] == [["name", "ilike", "azure"]]
    assert body["limit"] == 5
    assert "args" not in body
    assert [(p.id, p.name, p.email, p.city) for p in partners] == [
        (7, "Azure Interior", None, "Fremont")
    ]


def test_search_partners_escapes_like_wildcards() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[])

    _gateway(handler).search_partners("50%_off", limit=5)

    domain = json.loads(seen[0].content)["domain"]
    assert domain == [["name", "ilike", "50\\%\\_off"]]


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, ERPAuthenticationError),
        (403, ERPPermissionError),
        (404, ERPNotFoundError),
        (500, ERPUnavailableError),
        (503, ERPUnavailableError),
        (400, ERPError),
        (422, ERPError),
    ],
)
def test_http_errors_are_translated_without_leaking_the_body(
    status: int, error: type[ERPError]
) -> None:
    gateway = _gateway(lambda _: httpx.Response(status, text=SENSITIVE_BODY))

    with pytest.raises(error) as raised:
        gateway.search_partners("x", limit=1)

    assert type(raised.value) is error
    assert SENSITIVE_BODY not in str(raised.value)
    assert API_KEY not in str(raised.value)


def test_401_message_tells_the_user_the_key_is_invalid_or_expired() -> None:
    gateway = _gateway(lambda _: httpx.Response(401))

    with pytest.raises(ERPAuthenticationError, match="API key"):
        gateway.search_partners("x", limit=1)


def test_network_failure_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(ERPUnavailableError):
        _gateway(handler).search_partners("x", limit=1)


def test_timeout_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ERPUnavailableError):
        _gateway(handler).search_partners("x", limit=1)


def test_unexpected_response_shape_is_an_erp_error() -> None:
    gateway = _gateway(lambda _: httpx.Response(200, json={"not": "a list"}))

    with pytest.raises(ERPError):
        gateway.search_partners("x", limit=1)


def _version(major: int) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/web/version"
        return httpx.Response(
            200, json={"version": f"{major}.0", "version_info": [major, 0, 0, "final", 0, ""]}
        )

    return handler


@pytest.mark.parametrize("major", [19, 20])
def test_supported_versions_are_accepted(major: int) -> None:
    assert _gateway(_version(major)).check_version() == major


@pytest.mark.parametrize("major", [17, 18])
def test_versions_before_19_are_rejected(major: int) -> None:
    with pytest.raises(UnsupportedVersionError, match="19"):
        _gateway(_version(major)).check_version()


def test_ping_is_false_when_odoo_does_not_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    assert _gateway(handler).ping() is False


def test_ping_is_true_when_odoo_answers() -> None:
    assert _gateway(_version(19)).ping() is True


# --- sales_summary -----------------------------------------------------------------

PERIOD = (date(2026, 1, 1), date(2026, 1, 31))
EXPECTED_DOMAIN = [
    ["state", "=", "sale"],
    ["date_order", ">=", "2026-01-01 00:00:00"],
    ["date_order", "<", "2026-02-01 00:00:00"],
]


def _recording(
    responses: list[object],
) -> tuple[OdooJson2Gateway, list[tuple[str, dict[str, object]]]]:
    calls: list[tuple[str, dict[str, object]]] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json=queue.pop(0))

    return _gateway(handler), calls


def test_sales_summary_without_grouping_makes_one_call_and_has_no_groups() -> None:
    gateway, calls = _recording(
        [[{"amount_untaxed:sum": 150.5, "__count": 3, "__extra_domain": []}]]
    )

    summary = gateway.sales_summary(*PERIOD, group_by="none", limit=10)

    assert (summary.total_untaxed, summary.order_count, summary.groups) == (150.5, 3, ())
    assert len(calls) == 1
    path, body = calls[0]
    assert path == "/json/2/sale.order/formatted_read_group"
    assert body["domain"] == EXPECTED_DOMAIN
    assert body["groupby"] == []
    assert body["aggregates"] == ["amount_untaxed:sum", "__count"]


def test_sales_summary_of_empty_period_is_zero_even_when_odoo_returns_false() -> None:
    gateway, _ = _recording([[{"amount_untaxed:sum": False, "__count": 0}]])

    summary = gateway.sales_summary(*PERIOD, group_by="none", limit=10)

    assert (summary.total_untaxed, summary.order_count) == (0.0, 0)


def test_sales_summary_by_partner_groups_orders_and_limits_in_odoo() -> None:
    gateway, calls = _recording(
        [
            [{"amount_untaxed:sum": 300.0, "__count": 2}],
            [
                {"partner_id": [7, "Azure"], "amount_untaxed:sum": 200.0, "__count": 1},
                {"partner_id": [8, "Deco"], "amount_untaxed:sum": 100.0, "__count": 1},
            ],
        ]
    )

    summary = gateway.sales_summary(*PERIOD, group_by="partner", limit=2)

    assert [(g.key_id, g.key_name, g.total_untaxed, g.order_count) for g in summary.groups] == [
        (7, "Azure", 200.0, 1),
        (8, "Deco", 100.0, 1),
    ]
    path, body = calls[1]
    assert path == "/json/2/sale.order/formatted_read_group"
    assert body["groupby"] == ["partner_id"]
    assert body["order"] == "amount_untaxed:sum desc"
    assert body["limit"] == 2


def test_sales_summary_by_product_reads_order_lines_and_counts_distinct_orders() -> None:
    gateway, calls = _recording(
        [
            [{"amount_untaxed:sum": 300.0, "__count": 2}],
            [
                {
                    "product_id": [3, "Chair"],
                    "price_subtotal:sum": 300.0,
                    "order_id:count_distinct": 2,
                }
            ],
        ]
    )

    summary = gateway.sales_summary(*PERIOD, group_by="product", limit=5)

    assert [(g.key_id, g.total_untaxed, g.order_count) for g in summary.groups] == [(3, 300.0, 2)]
    path, body = calls[1]
    assert path == "/json/2/sale.order.line/formatted_read_group"
    assert body["domain"] == [
        ["order_id.state", "=", "sale"],
        ["order_id.date_order", ">=", "2026-01-01 00:00:00"],
        ["order_id.date_order", "<", "2026-02-01 00:00:00"],
        ["product_id", "!=", False],
    ]
    assert body["groupby"] == ["product_id"]
    assert body["order"] == "price_subtotal:sum desc"
