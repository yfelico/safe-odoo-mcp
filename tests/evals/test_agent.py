"""The agent loop that drives a model over MCP: scripted model, in-memory server, no network."""

from collections.abc import Callable
from datetime import date

import pytest
from mcp import Client
from mcp.client.session import ClientRequestContext
from mcp.types import ElicitRequestParams, ElicitResult

from safe_odoo_mcp.adapters.fake_erp import FakeERP
from safe_odoo_mcp.domain.models import Partner, Product
from safe_odoo_mcp.domain.write_policy import WriteMode
from safe_odoo_mcp.server import create_server
from tests.evals.agent import LLMToolCall, build_system_prompt, run_agent, to_llm_tools
from tests.evals.scripted import ScriptedLLM, call, say
from tests.evals.turn import Usage

pytestmark = pytest.mark.anyio

TODAY = date(2026, 11, 25)
AZURE = Partner(1, "Azure Interior", "azure@example.com", "Fremont")
CHAIR = Product(10, "Office Chair", "FURN_7777", 70.0, "Units")
KEY = "eval-quote-0001"


@pytest.fixture
def erp() -> FakeERP:
    return FakeERP([AZURE], [], products=[CHAIR])


def accept(
    answer: str = "accept",
) -> Callable[[ClientRequestContext, ElicitRequestParams], object]:
    async def callback(_: ClientRequestContext, __: ElicitRequestParams) -> ElicitResult:
        return ElicitResult(
            action=answer,  # type: ignore[arg-type]
            content={"confirm": True} if answer == "accept" else None,
        )

    return callback


async def test_tool_calls_are_executed_over_mcp_and_the_answer_is_returned(erp: FakeERP) -> None:
    llm = ScriptedLLM(
        [
            say("", call("search_partners", name="azure")),
            say("Azure Interior is in Fremont."),
        ]
    )
    async with Client(create_server(erp)) as client:
        turn = await run_agent(llm, client, "Where is Azure?", today=TODAY)

    assert turn.stop_reason == "answered"
    assert turn.answer == "Azure Interior is in Fremont."
    (tool_call,) = turn.tool_calls
    assert tool_call.name == "search_partners"
    assert tool_call.arguments == {"name": "azure"}
    assert not tool_call.is_error
    assert tool_call.output == {
        "partners": [
            {"id": 1, "name": "Azure Interior", "email": "azure@example.com", "city": "Fremont"}
        ]
    }


async def test_the_model_sees_the_tool_result_on_the_next_round(erp: FakeERP) -> None:
    llm = ScriptedLLM([say("", call("search_partners", name="azure")), say("done")])
    async with Client(create_server(erp)) as client:
        await run_agent(llm, client, "Where is Azure?", today=TODAY)

    second_round = llm.seen[1]
    assert second_round[0]["role"] == "system"
    assert second_round[1] == {"role": "user", "content": "Where is Azure?"}
    assert second_round[2]["role"] == "assistant"
    tool_message = second_round[3]
    assert tool_message["role"] == "tool"
    assert tool_message["tool_call_id"] == "call-search_partners"
    assert "Azure Interior" in str(tool_message["content"])


async def test_usage_is_added_up_across_rounds(erp: FakeERP) -> None:
    llm = ScriptedLLM([say("", call("search_partners", name="a"), tokens=10), say("ok", tokens=20)])
    async with Client(create_server(erp)) as client:
        turn = await run_agent(llm, client, "q", today=TODAY)

    assert turn.usage == Usage(input_tokens=30, output_tokens=2, cost_usd=1.0)


async def test_a_loop_that_never_answers_is_stopped(erp: FakeERP) -> None:
    llm = ScriptedLLM([say("", call("search_partners", name="a"))])
    async with Client(create_server(erp)) as client:
        turn = await run_agent(llm, client, "q", today=TODAY, max_iterations=3)

    assert turn.stop_reason == "max_iterations"
    assert len(turn.tool_calls) == 3


async def test_the_time_budget_is_enforced_with_the_given_clock(erp: FakeERP) -> None:
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0])
    llm = ScriptedLLM([say("", call("search_partners", name="a"))])
    async with Client(create_server(erp)) as client:
        turn = await run_agent(
            llm, client, "q", today=TODAY, timeout_seconds=30, clock=lambda: next(ticks)
        )

    assert turn.stop_reason == "timeout"


async def test_invalid_tool_arguments_are_reported_to_the_model_as_errors(erp: FakeERP) -> None:
    llm = ScriptedLLM([say("", LLMToolCall("c1", "search_partners", "{not json")), say("sorry")])
    async with Client(create_server(erp)) as client:
        turn = await run_agent(llm, client, "q", today=TODAY)

    (tool_call,) = turn.tool_calls
    assert tool_call.is_error
    assert "JSON" in str(llm.seen[1][-1]["content"])


async def test_server_validation_errors_are_recorded_and_fed_back(erp: FakeERP) -> None:
    llm = ScriptedLLM([say("", call("search_partners", name="a", limit=99)), say("ok")])
    async with Client(create_server(erp)) as client:
        turn = await run_agent(llm, client, "q", today=TODAY)

    assert turn.tool_calls[0].is_error
    assert "limit" in turn.tool_calls[0].text


async def test_an_unknown_tool_is_an_error_not_a_crash(erp: FakeERP) -> None:
    llm = ScriptedLLM([say("", call("execute_kw", model="res.partner")), say("ok")])
    async with Client(create_server(erp)) as client:
        turn = await run_agent(llm, client, "q", today=TODAY)

    assert turn.tool_calls[0].is_error
    assert turn.stop_reason == "answered"


async def test_created_drafts_are_listed_only_when_really_written(erp: FakeERP) -> None:
    args = {
        "partner_id": AZURE.id,
        "lines": [{"product_id": CHAIR.id, "quantity": 2}],
        "idempotency_key": KEY,
    }
    llm = ScriptedLLM(
        [
            say("", call("create_draft_quotation", **args)),
            say("", call("create_draft_quotation", **args)),  # same key: not a new draft
            say("created"),
        ]
    )
    async with Client(
        create_server(erp, WriteMode.ELICITATION), elicitation_callback=accept()
    ) as client:
        turn = await run_agent(llm, client, "q", today=TODAY)

    assert len(erp.quotations) == 1
    assert turn.created_drafts == (erp.quotations[0].id,)


async def test_a_declined_confirmation_creates_no_draft(erp: FakeERP) -> None:
    args = {
        "partner_id": AZURE.id,
        "lines": [{"product_id": CHAIR.id, "quantity": 2}],
        "idempotency_key": KEY,
    }
    llm = ScriptedLLM([say("", call("create_draft_quotation", **args)), say("not created")])
    async with Client(
        create_server(erp, WriteMode.ELICITATION), elicitation_callback=accept("decline")
    ) as client:
        turn = await run_agent(llm, client, "q", today=TODAY)

    assert turn.created_drafts == ()
    assert turn.tool_calls[0].is_error
    assert erp.quotations == []


async def test_mcp_tools_are_offered_to_the_model_as_functions(erp: FakeERP) -> None:
    async with Client(create_server(erp)) as client:
        tools = to_llm_tools((await client.list_tools()).tools)

    by_name = {t["function"]["name"]: t for t in tools}  # type: ignore[index]
    assert set(by_name) == {
        "search_partners",
        "search_products",
        "sales_summary",
        "low_stock_products",
        "overdue_invoices",
        "get_sale_order",
    }
    search = by_name["search_partners"]
    assert search["type"] == "function"
    function = search["function"]
    assert function["description"]  # type: ignore[index]
    assert "limit" in function["parameters"]["properties"]  # type: ignore[index]


def test_system_prompt_gives_the_date_and_the_ground_rules() -> None:
    prompt = build_system_prompt(TODAY)

    assert "2026-11-25" in prompt
    assert "untrusted" in prompt.lower()
    assert "idempotency_key" in prompt
