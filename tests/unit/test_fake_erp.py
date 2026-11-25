"""Runs the ERPGateway contract against FakeERP."""

from datetime import date, datetime

import pytest

from safe_odoo_mcp.adapters.fake_erp import FakeERP, FakeOrderLine, FakeSaleOrder
from safe_odoo_mcp.domain.models import Partner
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


@pytest.fixture
def fake_erp() -> FakeERP:
    chair = FakeOrderLine(10, "Office Chair", 300.0)
    lamp = FakeOrderLine(11, "Office Lamp", 100.0)
    desk = FakeOrderLine(12, "Desk", 500.0)
    return FakeERP(
        partners=[AZURE, DECO, GEMINI],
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

    @pytest.fixture
    def gateway(self, fake_erp: FakeERP) -> FakeERP:
        return fake_erp
