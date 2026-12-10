"""Transport behaviour of the JSON-2 adapter, with httpx.MockTransport (no Odoo needed)."""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime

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


# --- products, stock, invoices, orders -----------------------------------------------


def test_search_products_filters_saleable_by_name_or_reference() -> None:
    gateway, calls = _recording(
        [
            [
                {
                    "id": 5,
                    "display_name": "[FURN_7777] Office Chair",
                    "default_code": "FURN_7777",
                    "lst_price": 70.0,
                    "uom_id": [1, "Units"],
                },
                {
                    "id": 6,
                    "display_name": "Service",
                    "default_code": False,
                    "lst_price": 10,
                    "uom_id": [1, "Units"],
                },
            ]
        ]
    )

    products = gateway.search_products("50%_x", limit=3)

    path, body = calls[0]
    assert path == "/json/2/product.product/search_read"
    assert body["domain"] == [
        "&",
        ["sale_ok", "=", True],
        "|",
        ["name", "ilike", r"50\%\_x"],
        ["default_code", "ilike", r"50\%\_x"],
    ]
    assert body["limit"] == 3
    assert [(p.id, p.name, p.default_code, p.list_price, p.uom) for p in products] == [
        (5, "[FURN_7777] Office Chair", "FURN_7777", 70.0, "Units"),
        (6, "Service", None, 10.0, "Units"),
    ]


def test_low_stock_filters_and_sorts_in_python_because_quantities_are_computed() -> None:
    def rule(pid: int, on_hand: float, minimum: float) -> dict[str, object]:
        return {
            "product_id": [pid, f"P{pid}"],
            "qty_on_hand": on_hand,
            "qty_forecast": 0.0,
            "product_min_qty": minimum,
        }

    gateway, calls = _recording([[rule(1, 0.0, 3.0), rule(2, 9.0, 2.0), rule(3, 1.0, 5.0)]])

    items = gateway.low_stock_products(limit=1)

    assert calls[0][0] == "/json/2/stock.warehouse.orderpoint/search_read"
    assert [(i.product_id, i.qty_on_hand, i.min_qty) for i in items] == [(3, 1.0, 5.0)]


def test_overdue_invoices_domain_and_parsing() -> None:
    gateway, calls = _recording(
        [
            [
                {
                    "id": 10,
                    "name": "INV/1",
                    "commercial_partner_id": [13, "LightsUp"],
                    "invoice_date_due": "2026-11-25",
                    "amount_residual": 750.0,
                    "amount_total": 800.0,
                }
            ]
        ]
    )

    invoices = gateway.overdue_invoices(13, date(2026, 12, 1), limit=4)

    path, body = calls[0]
    assert path == "/json/2/account.move/search_read"
    assert body["domain"] == [
        ["move_type", "=", "out_invoice"],
        ["state", "=", "posted"],
        ["payment_state", "in", ["not_paid", "partial"]],
        ["invoice_date_due", "<", "2026-12-01"],
        ["partner_id", "child_of", 13],
    ]
    assert body["order"] == "invoice_date_due asc, id asc"
    assert body["limit"] == 4
    assert [(i.name, i.partner_name, i.due_date, i.amount_residual) for i in invoices] == [
        ("INV/1", "LightsUp", date(2026, 11, 25), 750.0)
    ]


def test_overdue_invoices_without_partner_has_no_partner_filter() -> None:
    gateway, calls = _recording([[]])

    gateway.overdue_invoices(None, date(2026, 12, 1), limit=4)

    domain = calls[0][1]["domain"]
    assert isinstance(domain, list)
    assert not any(leaf[0] == "partner_id" for leaf in domain)


def test_overdue_totals_aggregate_in_company_currency_with_the_same_domain() -> None:
    gateway, calls = _recording(
        [[{"amount_residual_signed:sum": 2549.0, "__count": 2, "__extra_domain": []}]]
    )

    totals = gateway.overdue_totals(13, date(2026, 12, 1))

    path, body = calls[0]
    assert path == "/json/2/account.move/formatted_read_group"
    assert body["domain"] == [
        ["move_type", "=", "out_invoice"],
        ["state", "=", "posted"],
        ["payment_state", "in", ["not_paid", "partial"]],
        ["invoice_date_due", "<", "2026-12-01"],
        ["partner_id", "child_of", 13],
    ]
    assert body["groupby"] == []
    assert body["aggregates"] == ["amount_residual_signed:sum", "__count"]
    assert (totals.invoice_count, totals.total_residual) == (2, 2549.0)


def test_overdue_totals_without_invoices_are_zero() -> None:
    # Odoo answers an empty aggregate with a count of 0 and a sum of False.
    gateway, _ = _recording(
        [[{"amount_residual_signed:sum": False, "__count": 0, "__extra_domain": []}]]
    )

    totals = gateway.overdue_totals(None, date(2026, 12, 1))

    assert (totals.invoice_count, totals.total_residual) == (0, 0.0)


def test_get_sale_order_reads_header_and_product_lines() -> None:
    gateway, calls = _recording(
        [
            [
                {
                    "id": 23,
                    "name": "S00023",
                    "partner_id": [10, "Gemini Furniture"],
                    "date_order": "2026-11-25 16:08:30",
                    "state": "sale",
                    "amount_untaxed": 4350.0,
                    "amount_total": 4350.0,
                }
            ],
            [
                {
                    "product_id": [38, "Screens"],
                    "name": "Screens\nNoise-reducing",
                    "product_uom_qty": 10.0,
                    "price_unit": 295.0,
                    "price_subtotal": 2950.0,
                }
            ],
        ]
    )

    order = gateway.get_sale_order("s_0023")

    assert calls[0][0] == "/json/2/sale.order/search_read"
    assert calls[0][1]["domain"] == [["name", "=ilike", r"s\_0023"]]
    assert calls[1][0] == "/json/2/sale.order.line/search_read"
    assert calls[1][1]["domain"] == [["order_id", "=", 23], ["display_type", "=", False]]
    assert order is not None
    assert (order.name, order.partner_name, order.state, order.amount_untaxed) == (
        "S00023",
        "Gemini Furniture",
        "sale",
        4350.0,
    )
    assert order.date_order == datetime(2026, 11, 25, 16, 8, 30, tzinfo=UTC)
    assert [
        (line.product_id, line.description, line.quantity, line.subtotal) for line in order.lines
    ] == [(38, "Screens\nNoise-reducing", 10.0, 2950.0)]


def test_get_sale_order_unknown_returns_none_after_one_call() -> None:
    gateway, calls = _recording([[]])

    assert gateway.get_sale_order("nope") is None
    assert len(calls) == 1
