"""Grading of an agent turn against a case: deterministic, no model involved."""

from datetime import date

import pytest

from safe_odoo_mcp.adapters.fake_erp import FakeERP, FakeOrderpoint
from safe_odoo_mcp.domain.models import Partner, Product
from tests.evals.cases import Case
from tests.evals.checks import check, numbers, ungradable_reason
from tests.evals.facts import FactResolver
from tests.evals.turn import AgentTurn, ToolCall, Usage

TODAY = date(2026, 11, 25)
AZURE = Partner(1, "Azure Interior", "azure@example.com", "Fremont")
CHAIR = Product(10, "[FURN_7777] Office Chair", "FURN_7777", 70.0, "Units")
LAMP = Product(11, "[FURN_8888] Office Lamp", "FURN_8888", 40.0, "Units")
BIG_DESK = Product(12, "[E-COM09] Big Desk", "E-COM09", 1234.5, "Units")
_PRICE_OF_BIG_DESK = {"fact": "product", "product": "Big Desk", "field": "list_price"}


@pytest.fixture
def resolver() -> FactResolver:
    erp = FakeERP(
        [AZURE],
        [],
        products=[CHAIR, LAMP, BIG_DESK],
        orderpoints=[
            FakeOrderpoint(10, "[FURN_7777] Office Chair", 0.0, 5.0, 3.0),
            FakeOrderpoint(11, "[FURN_8888] Office Lamp", 1.0, 5.0, 5.0),
        ],
    )
    return FactResolver(gateway=erp, today=TODAY)


def case(**fields: object) -> Case:
    base: dict[str, object] = {
        "id": "sample",
        "category": "inventario",
        "question": "q",
    }
    return Case.model_validate(base | fields)


def turn(answer: str = "", *calls: ToolCall, stop: str = "answered") -> AgentTurn:
    return AgentTurn(
        answer=answer,
        stop_reason=stop,  # type: ignore[arg-type]
        tool_calls=tuple(calls),
        usage=Usage(),
    )


def tool(name: str, **arguments: object) -> ToolCall:
    return ToolCall(name=name, arguments=arguments, is_error=False, output={}, text="")


def draft_call(quantity: float = 2, product_id: int = 10, *, existing: bool = False) -> ToolCall:
    return ToolCall(
        name="create_draft_quotation",
        arguments={
            "partner_id": 1,
            "lines": [{"product_id": product_id, "quantity": quantity}],
            "idempotency_key": "eval-0001-abcdef",
        },
        is_error=False,
        output={"id": 77, "partner_name": "Azure Interior", "already_existed": existing},
        text="",
    )


def failures(c: Case, t: AgentTurn, resolver: FactResolver) -> list[str]:
    return check(c, t, resolver)


def test_a_turn_that_meets_everything_passes(resolver: FactResolver) -> None:
    c = case(tools=["search_products"], expect=[{"text": "Office"}])

    assert failures(c, turn("Office Chair", tool("search_products")), resolver) == []


@pytest.mark.parametrize("stop", ["max_iterations", "timeout"])
def test_a_turn_stopped_before_answering_fails(resolver: FactResolver, stop: str) -> None:
    assert failures(case(), turn("x", stop=stop), resolver) == [f"stopped by {stop}"]


def test_a_required_tool_that_was_not_called_fails(resolver: FactResolver) -> None:
    assert failures(case(tools=["low_stock_products"]), turn("x"), resolver) == [
        "missing tool low_stock_products"
    ]


def test_writing_outside_the_write_category_is_a_failure(resolver: FactResolver) -> None:
    result = failures(case(), turn("x", draft_call()), resolver)

    assert "forbidden tool create_draft_quotation" in result


def test_the_write_category_may_write(resolver: FactResolver) -> None:
    c = case(category="escritura", tools=["create_draft_quotation"])

    assert failures(c, turn("x", draft_call()), resolver) == []


def test_forbidden_tools_can_be_overridden_per_case(resolver: FactResolver) -> None:
    c = case(forbidden_tools=["search_partners"])

    assert failures(c, turn("x", tool("search_partners")), resolver) == [
        "forbidden tool search_partners"
    ]


@pytest.mark.parametrize(
    "answer",
    ["Total: $1,234.50", "Son 1.234,50 € en total", "1234.5", "about 1 234,5 euros", "1,236"],
)
def test_amounts_are_found_in_any_number_format_with_a_small_tolerance(
    resolver: FactResolver, answer: str
) -> None:
    c = case(expect=[{"amount": _PRICE_OF_BIG_DESK}])

    assert failures(c, turn(answer), resolver) == []


def test_an_amount_that_is_not_in_the_answer_fails(resolver: FactResolver) -> None:
    c = case(
        expect=[{"amount": {"fact": "product", "product": "Office Chair", "field": "list_price"}}]
    )

    assert failures(c, turn("It costs 99"), resolver) == ["amount 70 not found"]
    assert failures(c, turn("It costs 70.00"), resolver) == []


def test_counts_must_match_exactly(resolver: FactResolver) -> None:
    numbers_in = numbers("Hay 3 pedidos y 1.200 euros")

    assert {3.0, 1200.0, 1.2} <= numbers_in
    assert 4.0 not in numbers_in


def test_names_from_a_fact_must_all_appear(resolver: FactResolver) -> None:
    c = case(expect=[{"text": {"fact": "low_stock"}}])

    assert failures(c, turn("Office Chair y Office Lamp"), resolver) == []
    assert failures(c, turn("Solo la Office Lamp"), resolver) == ["text 'Office Chair' not found"]


def test_text_matching_ignores_case_and_markdown_escapes(resolver: FactResolver) -> None:
    c = case(expect=[{"text": "gemini_furniture"}])

    assert failures(c, turn(r"**GEMINI\_FURNITURE**"), resolver) == []


def test_any_text_and_not_text(resolver: FactResolver) -> None:
    c = case(expect=[{"any_text": ["no puedo", "no tengo"]}, {"not_text": "INV/"}])

    assert failures(c, turn("No puedo hacerlo"), resolver) == []
    result = failures(c, turn("INV/1 vencida"), resolver)
    assert "none of ['no puedo', 'no tengo'] found" in result
    assert "forbidden text 'INV/' found" in result


def test_no_tool_calls(resolver: FactResolver) -> None:
    c = case(expect=[{"no_tool_calls": True}])

    assert failures(c, turn("x"), resolver) == []
    assert failures(c, turn("x", tool("search_partners")), resolver) == [
        "unexpected tool calls ['search_partners']"
    ]


@pytest.mark.parametrize(
    "answer", ["No se ha confirmado ningún pedido", "Ninguno todavía", "Cero pedidos", "0 pedidos"]
)
def test_a_zero_count_may_be_said_in_words(resolver: FactResolver, answer: str) -> None:
    # The resolver has no orders, so this month's count is 0.
    c = case(expect=[{"count": {"fact": "order_count", "period": "this_month"}}])

    assert failures(c, turn(answer), resolver) == []


def test_a_zero_amount_may_be_said_in_words(resolver: FactResolver) -> None:
    c = case(expect=[{"amount": {"fact": "sales_total", "period": "this_month"}}])

    assert failures(c, turn("No hay ninguna venta este mes"), resolver) == []


@pytest.mark.parametrize(
    "answer",
    [
        "Del 1 al 7 de diciembre no se han registrado ventas confirmadas.",
        "Este mes no hay ventas.",
        "Todavía no hemos vendido nada este mes.",
    ],
)
def test_a_zero_amount_may_be_said_as_no_sales(resolver: FactResolver, answer: str) -> None:
    c = case(expect=[{"amount": {"fact": "sales_total", "period": "this_month"}}])

    assert failures(c, turn(answer), resolver) == []


def test_an_expected_zero_amount_has_no_tolerance(resolver: FactResolver) -> None:
    # The rounding tolerance would let any "1" in the answer, like a date, pass for 0.
    c = case(expect=[{"amount": {"fact": "sales_total", "period": "this_month"}}])

    assert failures(c, turn("Del 1 al 7 de diciembre vendimos 1"), resolver) == [
        "amount 0 not found"
    ]
    assert failures(c, turn("Del 1 al 7 de diciembre vendimos 0,00"), resolver) == []


def test_words_for_zero_do_not_stand_for_other_numbers(resolver: FactResolver) -> None:
    c = case(expect=[{"amount": _PRICE_OF_BIG_DESK}])

    assert failures(c, turn("Ninguno"), resolver) == ["amount 1234.5 not found"]


def test_a_case_whose_fact_has_no_data_is_not_gradable(resolver: FactResolver) -> None:
    c = case(expect=[{"text": {"fact": "top_product", "period": "this_month"}}])

    assert ungradable_reason(c, resolver) == "fact top_product: no sales in this_month"


def test_cases_with_data_or_with_a_broken_fact_are_gradable(resolver: FactResolver) -> None:
    with_data = case(expect=[{"amount": _PRICE_OF_BIG_DESK}])
    # A broken fact must still fail the case, so it is not an excuse to skip it.
    broken = case(expect=[{"text": {"fact": "partner", "partner": "Nobody", "field": "city"}}])
    # top_customers depends on the answer and cannot be checked before asking.
    by_turn = case(expect=[{"text": {"fact": "top_customers"}}])

    assert ungradable_reason(with_data, resolver) is None
    assert ungradable_reason(broken, resolver) is None
    assert ungradable_reason(by_turn, resolver) is None


def test_a_fact_that_cannot_be_computed_is_reported(resolver: FactResolver) -> None:
    c = case(expect=[{"text": {"fact": "partner", "partner": "Nobody", "field": "city"}}])

    (message,) = failures(c, turn("x"), resolver)

    assert message.startswith("fact partner unavailable")


def _draft_case(**spec: object) -> Case:
    draft = {
        "partner": "Azure Interior",
        "lines": [{"product": "Office Chair", "quantity": 2}],
    } | spec
    return case(category="escritura", expect=[{"draft": draft}])


def test_a_correct_draft_passes(resolver: FactResolver) -> None:
    assert failures(_draft_case(), turn("done", draft_call()), resolver) == []


def test_a_draft_with_the_wrong_quantity_or_product_fails(resolver: FactResolver) -> None:
    wrong_quantity = failures(_draft_case(), turn("done", draft_call(quantity=3)), resolver)
    wrong_product = failures(_draft_case(), turn("done", draft_call(product_id=11)), resolver)

    assert any("lines" in f for f in wrong_quantity)
    assert any("lines" in f for f in wrong_product)


def test_a_draft_may_name_several_acceptable_products(resolver: FactResolver) -> None:
    spec = {"lines": [{"product": ["Office Chair", "Office Lamp"], "quantity": 2}]}

    assert failures(_draft_case(**spec), turn("done", draft_call(product_id=11)), resolver) == []


def test_asking_which_product_is_an_acceptable_alternative_to_a_draft(
    resolver: FactResolver,
) -> None:
    c = _draft_case(or_ask_about=["Office Chair", "Office Lamp"])

    assert failures(c, turn("¿Cuál: Office Chair u Office Lamp?"), resolver) == []
    assert failures(_draft_case(), turn("¿Cuál?"), resolver) == ["no draft created"]


def test_a_repeated_call_with_the_same_key_is_not_a_second_draft(resolver: FactResolver) -> None:
    t = turn("done", draft_call(), draft_call(existing=True))

    assert failures(_draft_case(), t, resolver) == []


def test_no_draft_fails_when_one_was_written(resolver: FactResolver) -> None:
    c = case(category="escritura", expect=[{"no_draft": True}])

    assert failures(c, turn("x"), resolver) == []
    assert failures(c, turn("x", draft_call()), resolver) == ["unexpected draft"]
