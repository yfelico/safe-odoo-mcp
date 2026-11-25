"""Business tools run against FakeERP, with no MCP involved."""

from datetime import date, datetime

import pytest
from pydantic import ValidationError

from safe_odoo_mcp.adapters.fake_erp import FakeERP, FakeOrderLine, FakeSaleOrder
from safe_odoo_mcp.domain.models import Partner
from safe_odoo_mcp.tools.sales_summary import SalesSummaryInput, sales_summary
from safe_odoo_mcp.tools.search_partners import SearchPartnersInput, search_partners

AZURE = Partner(1, "Azure Interior", "azure@example.com", "Fremont")
DECO = Partner(2, "Deco Addict", None, None)


@pytest.fixture
def erp() -> FakeERP:
    order = FakeSaleOrder(
        1,
        "S00001",
        AZURE.id,
        AZURE.name,
        datetime(2026, 1, 5),
        "sale",
        (FakeOrderLine(10, "Chair", 300.0), FakeOrderLine(11, "Lamp", 100.0)),
    )
    return FakeERP([AZURE, DECO], [order])


def test_search_partners_returns_structured_rows(erp: FakeERP) -> None:
    result = search_partners(erp, SearchPartnersInput(name="azure"))

    assert [(p.id, p.name, p.email, p.city) for p in result.partners] == [
        (1, "Azure Interior", "azure@example.com", "Fremont")
    ]


def test_search_partners_default_limit_is_5() -> None:
    assert SearchPartnersInput(name="x").limit == 5


@pytest.mark.parametrize("limit", [0, 21, -1])
def test_search_partners_rejects_out_of_range_limit(limit: int) -> None:
    with pytest.raises(ValidationError):
        SearchPartnersInput(name="x", limit=limit)


@pytest.mark.parametrize("name", ["", "   ", "x" * 101])
def test_search_partners_rejects_empty_or_huge_names(name: str) -> None:
    with pytest.raises(ValidationError):
        SearchPartnersInput(name=name)


def test_search_partners_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        SearchPartnersInput.model_validate({"name": "x", "domain": "[]"})


def test_sales_summary_returns_totals_and_groups(erp: FakeERP) -> None:
    result = sales_summary(
        erp,
        SalesSummaryInput(
            date_from=date(2026, 1, 1), date_to=date(2026, 1, 31), group_by="product"
        ),
    )

    assert (result.total_untaxed, result.order_count) == (400.0, 1)
    assert [(g.name, g.total_untaxed) for g in result.groups] == [("Chair", 300.0), ("Lamp", 100.0)]


def test_sales_summary_defaults() -> None:
    params = SalesSummaryInput(date_from=date(2026, 1, 1), date_to=date(2026, 1, 2))

    assert (params.group_by, params.limit) == ("none", 10)


def test_sales_summary_rejects_reversed_dates() -> None:
    with pytest.raises(ValidationError, match="date_from"):
        SalesSummaryInput(date_from=date(2026, 2, 1), date_to=date(2026, 1, 1))


def test_sales_summary_rejects_unknown_group_by() -> None:
    with pytest.raises(ValidationError):
        SalesSummaryInput.model_validate(
            {"date_from": "2026-01-01", "date_to": "2026-01-02", "group_by": "customer"}
        )


@pytest.mark.parametrize("limit", [0, 51])
def test_sales_summary_rejects_out_of_range_limit(limit: int) -> None:
    with pytest.raises(ValidationError):
        SalesSummaryInput(date_from=date(2026, 1, 1), date_to=date(2026, 1, 2), limit=limit)
