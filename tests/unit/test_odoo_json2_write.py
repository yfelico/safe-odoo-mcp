"""The controlled write through JSON-2, with httpx.MockTransport (no Odoo needed)."""

import json
from collections.abc import Callable

import httpx
import pytest

from safe_odoo_mcp.adapters.odoo_json2 import OdooJson2Gateway
from safe_odoo_mcp.domain.models import ERPNotFoundError, ERPUnavailableError, QuotationLine

ORDER_ID = 42
KEY = "quote-0001-abcdef"
PARTNER_ROW = {"id": 7, "name": "Azure Interior", "email": False, "city": False}
PRODUCT_ROW = {
    "id": 10,
    "display_name": "Office Chair",
    "default_code": False,
    "lst_price": 70.0,
    "uom_id": [1, "Units"],
}
ORDER_ROW = {
    "id": ORDER_ID,
    "name": "S00099",
    "partner_id": [7, "Azure Interior"],
    "date_order": "2026-03-01 10:00:00",
    "state": "draft",
    "amount_untaxed": 140.0,
    "amount_total": 161.0,
}


class FakeOdoo:
    """Routes JSON-2 calls by model and method, and records them."""

    def __init__(self, *, existing_order: bool = False, fail_message: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.existing_order = existing_order
        self.fail_message = fail_message

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/json/2/")
        body: dict[str, object] = json.loads(request.content)
        self.calls.append((path, body))
        routes: dict[str, Callable[[], httpx.Response]] = {
            "res.partner/search_read": lambda: httpx.Response(200, json=[PARTNER_ROW]),
            "product.product/search_read": lambda: httpx.Response(200, json=[PRODUCT_ROW]),
            "sale.order/search_read": lambda: httpx.Response(
                200, json=[ORDER_ROW] if self.existing_order or self._created else []
            ),
            "sale.order/create": lambda: httpx.Response(200, json=[ORDER_ID]),
            "sale.order/message_post": lambda: httpx.Response(
                500 if self.fail_message else 200, json={}
            ),
        }
        return routes[path]()

    @property
    def _created(self) -> bool:
        return any(path == "sale.order/create" for path, _ in self.calls)

    def bodies(self, path: str) -> list[dict[str, object]]:
        return [body for p, body in self.calls if p == path]


def _gateway(odoo: FakeOdoo) -> OdooJson2Gateway:
    client = httpx.Client(transport=httpx.MockTransport(odoo))
    return OdooJson2Gateway(url="http://odoo.test", db="demo", api_key="k", client=client)


def test_create_draft_quotation_sends_origin_key_and_lines_then_posts_the_note() -> None:
    odoo = FakeOdoo()

    quotation = _gateway(odoo).create_draft_quotation(
        7, [QuotationLine(10, 2.0)], KEY, "Creado vía MCP por Ana <b>desde</b> Claude"
    )

    (create,) = odoo.bodies("sale.order/create")
    assert create["vals_list"] == [
        {
            "partner_id": 7,
            "origin": f"mcp:{KEY}",
            "order_line": [[0, 0, {"product_id": 10, "product_uom_qty": 2.0}]],
        }
    ]
    (note,) = odoo.bodies("sale.order/message_post")
    assert note["ids"] == [ORDER_ID]
    assert "<b>" not in str(note["body"])  # the text is escaped, not trusted as HTML
    assert quotation.state == "draft"
    assert quotation.created
    assert quotation.attributed


def test_existing_key_returns_the_order_without_writing() -> None:
    odoo = FakeOdoo(existing_order=True)

    quotation = _gateway(odoo).create_draft_quotation(7, [QuotationLine(10, 1.0)], KEY, "note")

    assert not quotation.created
    assert quotation.id == ORDER_ID
    assert odoo.bodies("sale.order/create") == []
    assert odoo.bodies("sale.order/message_post") == []


def test_find_quotation_by_key_searches_by_origin() -> None:
    odoo = FakeOdoo(existing_order=True)

    found = _gateway(odoo).find_quotation_by_key(KEY)

    (search,) = odoo.bodies("sale.order/search_read")
    assert search["domain"] == [["origin", "=", f"mcp:{KEY}"]]
    assert found is not None
    assert not found.created


def test_unknown_partner_fails_before_creating_anything() -> None:
    class NoPartner(FakeOdoo):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("res.partner/search_read"):
                self.calls.append(("res.partner/search_read", {}))
                return httpx.Response(200, json=[])
            return super().__call__(request)

    odoo = NoPartner()

    with pytest.raises(ERPNotFoundError):
        _gateway(odoo).create_draft_quotation(7, [QuotationLine(10, 1.0)], KEY, "note")

    assert odoo.bodies("sale.order/create") == []


def test_unknown_product_fails_before_creating_anything() -> None:
    odoo = FakeOdoo()

    with pytest.raises(ERPNotFoundError):
        _gateway(odoo).create_draft_quotation(7, [QuotationLine(999, 1.0)], KEY, "note")

    assert odoo.bodies("sale.order/create") == []


def test_failed_note_keeps_the_draft_and_reports_it() -> None:
    odoo = FakeOdoo(fail_message=True)

    quotation = _gateway(odoo).create_draft_quotation(7, [QuotationLine(10, 1.0)], KEY, "note")

    assert quotation.created
    assert not quotation.attributed
    assert len(odoo.bodies("sale.order/create")) == 1


def test_failed_creation_is_not_retried() -> None:
    class CreateFails(FakeOdoo):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("sale.order/create"):
                self.calls.append(("sale.order/create", {}))
                return httpx.Response(503)
            return super().__call__(request)

    odoo = CreateFails()

    with pytest.raises(ERPUnavailableError):
        _gateway(odoo).create_draft_quotation(7, [QuotationLine(10, 1.0)], KEY, "note")

    assert len(odoo.bodies("sale.order/create")) == 1


def test_get_products_only_asks_for_saleable_products_by_id() -> None:
    odoo = FakeOdoo()

    products = _gateway(odoo).get_products([10, 999])

    (search,) = odoo.bodies("product.product/search_read")
    assert search["domain"] == [["id", "in", [10, 999]], ["sale_ok", "=", True]]
    assert [p.id for p in products] == [10]


def test_current_user_reads_the_name_of_the_uid_behind_the_key() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("context_get"):
            return httpx.Response(200, json={"lang": "en_US", "uid": 7})
        return httpx.Response(200, json=[{"id": 7, "name": "MCP Test User"}])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    gateway = OdooJson2Gateway(url="http://odoo.test", db="demo", api_key="k", client=client)

    assert gateway.current_user() == "MCP Test User"
