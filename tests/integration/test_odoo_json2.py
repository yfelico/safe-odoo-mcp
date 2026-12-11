"""Runs the ERPGateway contract against the Odoo demo database.

Requires ``docker compose --profile odoo19 up -d`` and ``./docker/init_odoo.sh``
(which fills ODOO_URL, ODOO_DB and ODOO_API_KEY in .env).
"""

import uuid
from collections.abc import Iterator, Sequence
from datetime import date, timedelta

import pytest

from safe_odoo_mcp.adapters.odoo_json2 import OdooJson2Gateway
from safe_odoo_mcp.config import Settings
from safe_odoo_mcp.domain.models import DraftQuotation, ERPAuthenticationError, QuotationLine
from tests.contract.erp_gateway_contract import ERPGatewayContract

pytestmark = pytest.mark.integration

# Odoo generates demo sale orders relative to the installation date.
_TODAY = date.today()
DEMO_PERIOD = (_TODAY - timedelta(days=730), _TODAY + timedelta(days=30))


class _DraftCleaningGateway(OdooJson2Gateway):
    """Remembers the drafts it creates so the tests can leave the demo database as they found it."""

    def __init__(self, *, url: str, db: str, api_key: str, timeout: float) -> None:
        super().__init__(url=url, db=db, api_key=api_key, timeout=timeout)
        self._created: list[int] = []

    def create_draft_quotation(
        self,
        partner_id: int,
        lines: Sequence[QuotationLine],
        idempotency_key: str,
        attribution: str,
    ) -> DraftQuotation:
        quotation = super().create_draft_quotation(partner_id, lines, idempotency_key, attribution)
        if quotation.created:
            self._created.append(quotation.id)
        return quotation

    def cancel_created_drafts(self) -> None:
        # The test user cannot delete orders. Clearing the origin frees the idempotency key,
        # which a cancelled order would otherwise keep answering to.
        if not self._created:
            return
        ids, self._created = self._created, []
        self._call("sale.order", "action_cancel", ids=ids)
        self._call("sale.order", "write", ids=ids, vals={"origin": False})


@pytest.fixture(scope="module")
def odoo() -> Iterator[_DraftCleaningGateway]:
    gateway = _DraftCleaningGateway.from_settings(Settings())
    try:
        yield gateway
    finally:
        gateway.cancel_created_drafts()


class TestOdooContract(ERPGatewayContract):
    partner_query = "in"  # e.g. "Azure Interior", "Gemini Furniture"
    sales_period = DEMO_PERIOD
    product_query = "desk"
    order_name = "S00023"
    # Demo invoices fall due on the installation day, so look one day ahead.
    overdue_as_of = _TODAY + timedelta(days=1)

    @pytest.fixture
    def gateway(self, odoo: OdooJson2Gateway) -> OdooJson2Gateway:
        return odoo


def test_finds_demo_customer(odoo: OdooJson2Gateway) -> None:
    assert "Azure Interior" in [p.name for p in odoo.search_partners("azure interior", limit=5)]


def test_detects_a_supported_version(odoo: OdooJson2Gateway) -> None:
    assert odoo.check_version() >= 19


def test_invalid_api_key_is_an_authentication_error() -> None:
    settings = Settings()
    bad = OdooJson2Gateway(url=settings.odoo_url, db=settings.odoo_db, api_key="not-a-real-key")

    with pytest.raises(ERPAuthenticationError):
        bad.search_partners("azure", limit=1)


def test_finds_product_by_reference(odoo: OdooJson2Gateway) -> None:
    assert [p.default_code for p in odoo.search_products("furn_7777", limit=5)] == ["FURN_7777"]


def test_demo_replenishment_rules_are_below_minimum(odoo: OdooJson2Gateway) -> None:
    names = {item.product_name for item in odoo.low_stock_products(limit=20)}

    assert {"[FURN_7777] Office Chair", "[FURN_8888] Office Lamp"} <= names


def test_draft_quotation_has_the_key_in_origin_and_a_note_in_the_chatter(
    odoo: OdooJson2Gateway,
) -> None:
    key = f"integration-{uuid.uuid4().hex}"
    partner = odoo.search_partners("azure interior", limit=1)[0]
    product = odoo.search_products("furn_7777", limit=1)[0]

    quotation = odoo.create_draft_quotation(
        partner.id, [QuotationLine(product.id, 2.0)], key, "Creado vía MCP por Test desde pytest"
    )

    order = odoo._call(
        "sale.order", "search_read", domain=[["id", "=", quotation.id]], fields=["origin", "state"]
    )
    assert order == [{"id": quotation.id, "origin": f"mcp:{key}", "state": "draft"}]
    notes = odoo._call(
        "mail.message",
        "search_read",
        domain=[["model", "=", "sale.order"], ["res_id", "=", quotation.id]],
        fields=["body", "message_type"],
    )
    assert any("Creado vía MCP por Test desde pytest" in str(n["body"]) for n in notes)  # type: ignore[index]


def test_drafts_created_by_the_tests_are_cancelled_and_lose_their_key(
    odoo: _DraftCleaningGateway,
) -> None:
    key = f"integration-{uuid.uuid4().hex}"
    partner = odoo.search_partners("azure interior", limit=1)[0]
    product = odoo.search_products("furn_7777", limit=1)[0]
    quotation = odoo.create_draft_quotation(
        partner.id, [QuotationLine(product.id, 1.0)], key, "Creado vía MCP por Test desde pytest"
    )

    odoo.cancel_created_drafts()

    order = odoo._call(
        "sale.order", "search_read", domain=[["id", "=", quotation.id]], fields=["origin", "state"]
    )
    assert order == [{"id": quotation.id, "origin": False, "state": "cancel"}]
    assert odoo.find_quotation_by_key(key) is None
