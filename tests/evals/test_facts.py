"""Expected values of eval cases, computed from the ERP instead of written by hand."""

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
from tests.evals.cases import Fact
from tests.evals.facts import FactError, FactResolver, NoDataError, period_bounds, plain_name
from tests.evals.turn import AgentTurn, ToolCall, Usage

TODAY = date(2026, 11, 25)
AZURE = Partner(1, "Azure Interior", "azure@example.com", "Fremont")
DECO = Partner(2, "Deco Addict", None, None)
CHAIR = Product(10, "[FURN_7777] Office Chair", "FURN_7777", 70.0, "Units")
LAMP = Product(11, "[FURN_8888] Office Lamp", "FURN_8888", 40.0, "Units")


def _order(order_id: int, partner: Partner, day: date, *lines: FakeOrderLine) -> FakeSaleOrder:
    return FakeSaleOrder(
        order_id,
        f"S{order_id:05d}",
        partner.id,
        partner.name,
        datetime.combine(day, datetime.min.time()),
        "sale",
        lines,
    )


@pytest.fixture
def resolver() -> FactResolver:
    chair = FakeOrderLine(10, "[FURN_7777] Office Chair", 300.0, quantity=2)
    lamp = FakeOrderLine(11, "[FURN_8888] Office Lamp", 100.0)
    erp = FakeERP(
        [AZURE, DECO],
        [
            _order(1, AZURE, date(2026, 11, 3), chair, lamp),
            _order(2, DECO, date(2026, 11, 10), chair),
            _order(3, AZURE, date(2026, 10, 15), lamp),
            _order(4, DECO, date(2026, 2, 1), lamp),
        ],
        products=[CHAIR, LAMP],
        orderpoints=[FakeOrderpoint(11, "[FURN_8888] Office Lamp", 1.0, 5.0, 5.0)],
        invoices=[
            FakeInvoice(OverdueInvoice(1, "INV/1", 2, "Deco Addict", date(2026, 11, 1), 90.0, 90.0))
        ],
    )
    return FactResolver(gateway=erp, today=TODAY)


def fact(**fields: object) -> Fact:
    return Fact.model_validate(fields)


def empty_turn(*calls: ToolCall) -> AgentTurn:
    return AgentTurn("", "answered", tuple(calls), Usage())


def resolve(resolver: FactResolver, turn: AgentTurn | None = None, **fields: object) -> object:
    return resolver(fact(**fields), turn or empty_turn())


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        ("this_month", (date(2026, 11, 1), date(2026, 11, 30))),
        ("last_month", (date(2026, 10, 1), date(2026, 10, 31))),
        ("this_year", (date(2026, 1, 1), date(2026, 11, 25))),
    ],
)
def test_period_bounds(period: str, expected: tuple[date, date]) -> None:
    assert period_bounds(period, TODAY) == expected  # type: ignore[arg-type]


def test_last_month_across_a_year_boundary() -> None:
    assert period_bounds("last_month", date(2026, 1, 15)) == (
        date(2025, 12, 1),
        date(2025, 12, 31),
    )


def test_plain_name_drops_the_internal_reference() -> None:
    assert plain_name("[FURN_7777] Office Chair") == "Office Chair"
    assert plain_name("Office Chair") == "Office Chair"


def test_sales_facts_come_from_the_summary_of_the_period(resolver: FactResolver) -> None:
    assert resolve(resolver, fact="sales_total", period="this_month") == 700.0
    assert resolve(resolver, fact="order_count", period="this_month") == 2.0
    assert resolve(resolver, fact="sales_total", period="last_month") == 100.0


def test_customer_sales_of_one_partner(resolver: FactResolver) -> None:
    value = resolve(resolver, fact="customer_sales", partner="Azure Interior", period="this_year")

    assert value == 500.0


def test_top_product_of_the_period(resolver: FactResolver) -> None:
    value = resolve(resolver, fact="top_product", period="this_month")

    assert value == ["[FURN_7777] Office Chair"]


def test_top_customers_use_the_period_the_model_asked_for(resolver: FactResolver) -> None:
    call = ToolCall(
        "sales_summary",
        {"date_from": "2026-10-01", "date_to": "2026-10-31", "group_by": "partner"},
        False,
        {},
        "",
    )

    assert resolve(resolver, empty_turn(call), fact="top_customers") == ["Azure Interior"]


def test_a_period_without_sales_has_no_data_to_grade_against() -> None:
    empty = FactResolver(gateway=FakeERP([AZURE], []), today=TODAY)

    with pytest.raises(NoDataError, match="no sales in this_month"):
        resolve(empty, fact="top_product", period="this_month")


def test_a_missing_partner_is_a_broken_case_not_missing_data(resolver: FactResolver) -> None:
    with pytest.raises(FactError) as raised:
        resolve(resolver, fact="customer_sales", partner="Nobody", period="this_year")

    assert not isinstance(raised.value, NoDataError)


def test_top_customers_need_a_sales_summary_by_partner(resolver: FactResolver) -> None:
    with pytest.raises(FactError, match="did not call"):
        resolve(resolver, fact="top_customers")


def test_low_stock_and_overdue_facts(resolver: FactResolver) -> None:
    assert resolve(resolver, fact="low_stock") == ["[FURN_8888] Office Lamp"]
    assert resolve(resolver, fact="overdue_invoices") == ["INV/1"]
    assert resolve(resolver, fact="overdue_total") == 90.0
    assert resolve(resolver, fact="overdue_total", partner="Azure Interior") == 0.0


def test_record_fields(resolver: FactResolver) -> None:
    assert resolve(resolver, fact="order", order="S00001", field="partner_name") == [
        "Azure Interior"
    ]
    assert resolve(resolver, fact="order", order="S00001", field="amount_total") == 400.0
    assert resolve(resolver, fact="order", order="S00001", field="line_products") == [
        "[FURN_7777] Office Chair",
        "[FURN_8888] Office Lamp",
    ]
    assert resolve(resolver, fact="product", product="Office Chair", field="list_price") == 70.0
    assert resolve(resolver, fact="product", product="Office Lamp", field="default_code") == [
        "FURN_8888"
    ]
    assert resolve(resolver, fact="partner", partner="Azure Interior", field="city") == ["Fremont"]


@pytest.mark.parametrize(
    "fields",
    [
        {"fact": "order", "order": "S99999", "field": "partner_name"},
        {"fact": "product", "product": "Nothing", "field": "list_price"},
        {"fact": "partner", "partner": "Nobody", "field": "city"},
        {"fact": "partner", "partner": "Deco Addict", "field": "email"},  # has no email
        {"fact": "top_product", "period": "last_month"},  # no sales: see below
    ],
)
def test_facts_about_missing_records_are_errors_not_empty_answers(
    resolver: FactResolver, fields: dict[str, object]
) -> None:
    if fields["fact"] == "top_product":
        resolver = FactResolver(gateway=FakeERP([], []), today=TODAY)

    with pytest.raises(FactError):
        resolve(resolver, **fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"fact": "sales_total"},  # needs a period
        {"fact": "order", "order": "S00001", "field": "not_a_field"},
        {"fact": "product", "field": "list_price"},  # needs a product
        {"fact": "partner", "partner": "Azure Interior", "field": "vat"},
    ],
)
def test_incomplete_facts_are_rejected_when_the_catalogue_is_loaded(
    fields: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="fact|field"):
        fact(**fields)
