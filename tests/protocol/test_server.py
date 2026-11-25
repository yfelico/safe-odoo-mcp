"""The MCP server exposes the tools correctly, driven by the SDK Client in memory."""

from datetime import datetime

import pytest
from mcp import Client

from safe_odoo_mcp.adapters.fake_erp import FakeERP, FakeOrderLine, FakeSaleOrder
from safe_odoo_mcp.domain.models import ERPAuthenticationError, Partner
from safe_odoo_mcp.server import create_server

pytestmark = pytest.mark.anyio

AZURE = Partner(1, "Azure Interior", "azure@example.com", "Fremont")


@pytest.fixture
def erp() -> FakeERP:
    order = FakeSaleOrder(
        1,
        "S00001",
        AZURE.id,
        AZURE.name,
        datetime(2026, 1, 5),
        "sale",
        (FakeOrderLine(10, "Chair", 300.0),),
    )
    return FakeERP([AZURE], [order])


async def test_exposes_exactly_the_phase_1_tools_as_read_only(erp: FakeERP) -> None:
    async with Client(create_server(erp)) as client:
        tools = (await client.list_tools()).tools

    assert {t.name for t in tools} == {"search_partners", "sales_summary"}
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.output_schema is not None
        assert tool.description


async def test_input_schema_declares_the_limits(erp: FakeERP) -> None:
    async with Client(create_server(erp)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}

    limit = tools["search_partners"].input_schema["properties"]["limit"]
    assert (limit["minimum"], limit["maximum"]) == (1, 20)


async def test_search_partners_returns_structured_content(erp: FakeERP) -> None:
    async with Client(create_server(erp)) as client:
        result = await client.call_tool("search_partners", {"name": "azure"})

    assert not result.is_error
    assert result.structured_content == {
        "partners": [
            {"id": 1, "name": "Azure Interior", "email": "azure@example.com", "city": "Fremont"}
        ]
    }


async def test_sales_summary_returns_structured_content(erp: FakeERP) -> None:
    args = {"date_from": "2026-01-01", "date_to": "2026-01-31", "group_by": "partner"}
    async with Client(create_server(erp)) as client:
        result = await client.call_tool("sales_summary", args)

    assert not result.is_error
    content = result.structured_content
    assert content is not None
    assert (content["total_untaxed"], content["order_count"]) == (300.0, 1)
    assert content["groups"] == [
        {"id": 1, "name": "Azure Interior", "total_untaxed": 300.0, "order_count": 1}
    ]


@pytest.mark.parametrize(
    ("tool", "args", "expected"),
    [
        ("search_partners", {"name": "azure", "limit": 21}, "limit"),
        ("search_partners", {"name": ""}, "name"),
        ("sales_summary", {"date_from": "2026-02-01", "date_to": "2026-01-01"}, "date_from"),
    ],
)
async def test_invalid_arguments_are_readable_tool_errors(
    erp: FakeERP, tool: str, args: dict[str, object], expected: str
) -> None:
    async with Client(create_server(erp)) as client:
        result = await client.call_tool(tool, args)

    assert result.is_error
    text = result.content[0].text  # type: ignore[union-attr]
    assert expected in text
    assert "Traceback" not in text


async def test_erp_errors_become_tool_errors_without_internals() -> None:
    class Failing(FakeERP):
        def search_partners(self, name: str, limit: int) -> list[Partner]:
            raise ERPAuthenticationError("The Odoo API key is invalid or has expired")

    async with Client(create_server(Failing([], []))) as client:
        result = await client.call_tool("search_partners", {"name": "x"})

    assert result.is_error
    text = result.content[0].text  # type: ignore[union-attr]
    assert "API key" in text
    assert "Traceback" not in text
