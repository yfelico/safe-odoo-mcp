"""create_draft_quotation over MCP: registration per write mode and elicitation flows."""

import json
import logging

import pytest
from mcp import Client
from mcp.client.session import ClientRequestContext
from mcp.types import ElicitRequestParams, ElicitResult

from safe_odoo_mcp.adapters.fake_erp import FakeERP
from safe_odoo_mcp.domain.models import Partner, Product
from safe_odoo_mcp.domain.write_policy import WriteMode
from safe_odoo_mcp.server import create_server
from tests.protocol.output_schema import schema_errors

pytestmark = pytest.mark.anyio

AZURE = Partner(1, "Azure Interior", "azure@example.com", "Fremont")
CHAIR = Product(10, "Office Chair", "FURN_7777", 70.0, "Units")
TOOL = "create_draft_quotation"
KEY = "quote-0001-abcdef"
ARGS = {
    "partner_id": AZURE.id,
    "lines": [{"product_id": CHAIR.id, "quantity": 2}],
    "idempotency_key": KEY,
}
NOTE_PREFIX = "Creado vía MCP por Fake User desde "


@pytest.fixture
def erp() -> FakeERP:
    return FakeERP([AZURE], [], products=[CHAIR])


class Answers:
    """Elicitation callback that answers with a fixed action and records the prompts."""

    def __init__(self, action: str, confirm: bool = True) -> None:
        self.action = action
        self.confirm = confirm
        self.messages: list[str] = []

    async def __call__(
        self, context: ClientRequestContext, params: ElicitRequestParams
    ) -> ElicitResult:
        self.messages.append(params.message)
        content = {"confirm": self.confirm} if self.action == "accept" else None
        return ElicitResult(action=self.action, content=content)  # type: ignore[arg-type]


async def test_off_mode_does_not_register_the_tool(erp: FakeERP) -> None:
    async with Client(create_server(erp, WriteMode.OFF)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        result = await client.call_tool(TOOL, ARGS)

    assert TOOL not in names
    assert result.is_error
    assert erp.quotations == []


async def test_default_mode_is_off(erp: FakeERP) -> None:
    async with Client(create_server(erp)) as client:
        names = {t.name for t in (await client.list_tools()).tools}

    assert TOOL not in names


@pytest.mark.parametrize(
    ("mode", "destructive"), [(WriteMode.ELICITATION, False), (WriteMode.CLIENT, True)]
)
async def test_write_modes_register_the_tool_with_honest_annotations(
    erp: FakeERP, mode: WriteMode, destructive: bool
) -> None:
    async with Client(create_server(erp, mode)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}

    annotations = tools[TOOL].annotations
    assert annotations is not None
    assert annotations.read_only_hint is False
    assert annotations.destructive_hint is destructive
    assert annotations.idempotent_hint is True
    assert annotations.title
    assert annotations.title != TOOL
    assert tools[TOOL].title == annotations.title
    assert tools[TOOL].output_schema is not None
    assert "idempotency_key" in tools[TOOL].input_schema["properties"]


async def test_elicitation_accepted_creates_the_draft(erp: FakeERP) -> None:
    answers = Answers("accept")
    async with Client(
        create_server(erp, WriteMode.ELICITATION), elicitation_callback=answers
    ) as client:
        result = await client.call_tool(TOOL, ARGS)

    assert not result.is_error
    content = result.structured_content
    assert content is not None
    assert content["state"] == "draft"
    assert content["already_existed"] is False
    assert len(erp.quotations) == 1
    (message,) = answers.messages
    assert "Azure Interior" in message
    assert "140.00" in message


@pytest.mark.parametrize("mode", [WriteMode.ELICITATION, WriteMode.CLIENT])
async def test_new_and_existing_drafts_match_the_declared_output_schema(
    erp: FakeERP, mode: WriteMode
) -> None:
    async with Client(create_server(erp, mode), elicitation_callback=Answers("accept")) as client:
        schema = {t.name: t.output_schema for t in (await client.list_tools()).tools}[TOOL]
        created = await client.call_tool(TOOL, ARGS)
        repeated = await client.call_tool(TOOL, ARGS)

    assert not created.is_error
    assert not repeated.is_error
    assert created.structured_content is not None
    assert repeated.structured_content is not None
    assert created.structured_content["already_existed"] is False
    assert repeated.structured_content["already_existed"] is True
    assert schema_errors(schema, created.structured_content) == []
    assert schema_errors(schema, repeated.structured_content) == []


@pytest.mark.parametrize(
    "answers", [Answers("decline"), Answers("cancel"), Answers("accept", confirm=False)]
)
async def test_elicitation_not_confirmed_writes_nothing(erp: FakeERP, answers: Answers) -> None:
    async with Client(
        create_server(erp, WriteMode.ELICITATION), elicitation_callback=answers
    ) as client:
        result = await client.call_tool(TOOL, ARGS)

    assert result.is_error
    assert erp.quotations == []


async def test_client_without_elicitation_writes_nothing_and_says_why(erp: FakeERP) -> None:
    async with Client(create_server(erp, WriteMode.ELICITATION)) as client:
        result = await client.call_tool(TOOL, ARGS)

    assert result.is_error
    text = result.content[0].text  # type: ignore[union-attr]
    assert "elicitation" in text.lower()
    assert erp.quotations == []


async def test_repeated_key_does_not_duplicate_nor_ask_again(erp: FakeERP) -> None:
    answers = Answers("accept")
    async with Client(
        create_server(erp, WriteMode.ELICITATION), elicitation_callback=answers
    ) as client:
        first = await client.call_tool(TOOL, ARGS)
        second = await client.call_tool(TOOL, ARGS)

    assert first.structured_content is not None
    assert second.structured_content is not None
    assert second.structured_content["id"] == first.structured_content["id"]
    assert second.structured_content["already_existed"] is True
    assert len(erp.quotations) == 1
    assert len(answers.messages) == 1


async def test_client_mode_writes_without_elicitation(erp: FakeERP) -> None:
    async with Client(create_server(erp, WriteMode.CLIENT)) as client:
        result = await client.call_tool(TOOL, ARGS)

    assert not result.is_error
    assert len(erp.quotations) == 1


async def test_chatter_note_carries_the_mcp_client_name(erp: FakeERP) -> None:
    async with Client(create_server(erp, WriteMode.CLIENT)) as client:
        result = await client.call_tool(TOOL, ARGS)

    assert result.structured_content is not None
    note = erp.notes[result.structured_content["id"]]
    assert note.startswith(NOTE_PREFIX)
    assert note.removeprefix(NOTE_PREFIX)


async def test_invalid_arguments_are_readable_tool_errors(erp: FakeERP) -> None:
    async with Client(create_server(erp, WriteMode.CLIENT)) as client:
        result = await client.call_tool(TOOL, ARGS | {"idempotency_key": "short"})

    assert result.is_error
    assert "idempotency_key" in result.content[0].text  # type: ignore[union-attr]
    assert erp.quotations == []


def _audit_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "safe_odoo_mcp.audit"]


async def test_audit_records_rejection_user_and_lengths_but_no_content(
    erp: FakeERP, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="safe_odoo_mcp.audit")
    async with Client(
        create_server(erp, WriteMode.ELICITATION), elicitation_callback=Answers("decline")
    ) as client:
        await client.call_tool(TOOL, ARGS)

    (line,) = _audit_lines(caplog)
    assert line["tool"] == TOOL
    assert line["outcome"] == "rejected"
    assert line["user"] == "Fake User"
    assert line["arg_chars"] == len(KEY)
    raw = " ".join(r.getMessage() for r in caplog.records)
    assert KEY not in raw
    assert "Azure" not in raw


async def test_audit_records_ok_with_row_count(
    erp: FakeERP, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="safe_odoo_mcp.audit")
    async with Client(create_server(erp, WriteMode.CLIENT)) as client:
        await client.call_tool(TOOL, ARGS)

    (line,) = _audit_lines(caplog)
    assert (line["outcome"], line["rows"], line["user"]) == ("ok", 1, "Fake User")


async def test_read_tools_are_audited_with_the_user_too(
    erp: FakeERP, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="safe_odoo_mcp.audit")
    async with Client(create_server(erp)) as client:
        await client.call_tool("search_partners", {"name": "azure"})

    (line,) = _audit_lines(caplog)
    assert line["user"] == "Fake User"
