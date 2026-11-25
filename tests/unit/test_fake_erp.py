"""Runs the ERPGateway contract against FakeERP."""

from datetime import date, datetime

import pytest

from safe_odoo_mcp.adapters.fake_erp import (
    FakeERP,
    FakeInvoice,
    FakeOrderLine,
    FakeOrderpoint,
    FakeSaleOrder,
)
from safe_odoo_mcp.domain.models import OverdueInvoice, Partner, Product
from tests.contract.erp_gateway_contract import ERPGatewayContract


def _order(order_id: int, partner: Partner, day: date, *lines: FakeOrderLine) -> FakeSaleOrder:
    return FakeSaleOrder(
        id=order_id,
        name=f"S{order_id:05d}",
        partner_id=partner.id,
        partner_name=partner.name,
        date_order=datetime.combine(day, datetime.min.time()),
        state="sale",
        lines=lines,
    )


AZURE = Partner(1, "Azure Interior", "azure@example.com", "Fremont")
DECO = Partner(2, "Deco Addict", None, "Pleasant Hill")
GEMINI = Partner(3, "Gemini Furniture", "gem@example.com", None)
PERIOD = (date(2026, 1, 1), date(2026, 1, 31))
PRODUCTS = [
    Product(10, "Office Chair", "FURN_7777", 70.0, "Units"),
    Product(11, "Office Lamp", "FURN_8888", 40.0, "Units"),
    Product(12, "Desk", None, 500.0, "Units"),
]
ORDERPOINTS = [
    FakeOrderpoint(10, "Office Chair", qty_on_hand=0.0, qty_forecast=35.0, min_qty=3.0),
    FakeOrderpoint(11, "Office Lamp", qty_on_hand=1.0, qty_forecast=10.0, min_qty=5.0),
    FakeOrderpoint(12, "Desk", qty_on_hand=9.0, qty_forecast=9.0, min_qty=2.0),  # fine
]


def _invoice(
    invoice_id: int, partner: Partner, due: date, residual: float, **kwargs: str
) -> FakeInvoice:
    return FakeInvoice(
        OverdueInvoice(
            invoice_id, f"INV/{invoice_id}", partner.id, partner.name, due, residual, 100.0
        ),
        **kwargs,
    )


INVOICES = [
    _invoice(1, DECO, date(2026, 1, 10), 100.0),
    _invoice(2, AZURE, date(2026, 1, 5), 60.0, payment_state="partial"),
    _invoice(3, AZURE, date(2026, 1, 1), 0.0, payment_state="paid"),  # paid: ignored
    _invoice(4, AZURE, date(2026, 1, 2), 50.0, state="draft"),  # not posted: ignored
    _invoice(5, AZURE, date(2026, 1, 3), 50.0, move_type="in_invoice"),  # vendor bill: ignored
]


@pytest.fixture
def fake_erp() -> FakeERP:
    chair = FakeOrderLine(10, "Office Chair", 300.0)
    lamp = FakeOrderLine(11, "Office Lamp", 100.0)
    desk = FakeOrderLine(12, "Desk", 500.0)
    return FakeERP(
        partners=[AZURE, DECO, GEMINI],
        products=PRODUCTS,
        orderpoints=ORDERPOINTS,
        invoices=INVOICES,
        orders=[
            _order(1, AZURE, date(2026, 1, 5), chair, lamp),
            _order(2, DECO, date(2026, 1, 31), desk),
            _order(3, AZURE, date(2026, 1, 20), desk),
            # Outside the period and unconfirmed: must not count.
            _order(4, GEMINI, date(2026, 2, 1), chair),
            FakeSaleOrder(5, "S00005", GEMINI.id, GEMINI.name, datetime(2026, 1, 10), "draft", ()),
        ],
    )


class TestFakeERPContract(ERPGatewayContract):
    partner_query = "e"
    sales_period = PERIOD
    product_query = "office"
    order_name = "S00001"
    overdue_as_of = date(2026, 2, 1)

    @pytest.fixture
    def gateway(self, fake_erp: FakeERP) -> FakeERP:
        return fake_erp
