"""create_draft_quotation against FakeERP: validation, confirmation and idempotency."""

import pytest
from pydantic import ValidationError

from safe_odoo_mcp.adapters.fake_erp import FakeERP
from safe_odoo_mcp.domain.models import ERPError, ERPNotFoundError, Partner, Product
from safe_odoo_mcp.domain.write_policy import Confirmation, WriteRejectedError
from safe_odoo_mcp.tools.create_draft_quotation import (
    MAX_LINES,
    CreateDraftQuotationInput,
    create_draft_quotation,
)

pytestmark = pytest.mark.anyio

AZURE = Partner(1, "Azure Interior", "azure@example.com", "Fremont")
CHAIR = Product(10, "Office Chair", "FURN_7777", 70.0, "Units")
LAMP = Product(11, "Office Lamp", "FURN_8888", 40.0, "Units")
KEY = "quote-0001-abcdef"


def _input(**overrides: object) -> CreateDraftQuotationInput:
    data: dict[str, object] = {
        "partner_id": AZURE.id,
        "lines": [
            {"product_id": CHAIR.id, "quantity": 2},
            {"product_id": LAMP.id, "quantity": 1},
        ],
        "idempotency_key": KEY,
    }
    return CreateDraftQuotationInput.model_validate(data | overrides)


class Recorder:
    """A confirmer that answers with a fixed decision and remembers what it was shown."""

    def __init__(self, answer: Confirmation) -> None:
        self.answer = answer
        self.summaries: list[str] = []

    async def __call__(self, summary: str) -> Confirmation:
        self.summaries.append(summary)
        return self.answer


@pytest.fixture
def erp() -> FakeERP:
    return FakeERP([AZURE], [], products=[CHAIR, LAMP])


@pytest.mark.parametrize(
    "overrides",
    [
        {"lines": []},
        {"lines": [{"product_id": 10, "quantity": 1}] * 2},  # repeated product
        {"lines": [{"product_id": 10, "quantity": 0}]},
        {"lines": [{"product_id": 10, "quantity": -1}]},
        {"lines": [{"product_id": 0, "quantity": 1}]},
        {"partner_id": 0},
        {"idempotency_key": "short"},
        {"idempotency_key": "has spaces in it!"},
        {"idempotency_key": "x" * 65},
        {"unexpected": 1},
    ],
)
def test_invalid_input_is_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _input(**overrides)


def test_more_than_the_maximum_number_of_lines_is_rejected() -> None:
    lines = [{"product_id": i + 1, "quantity": 1} for i in range(MAX_LINES + 1)]

    with pytest.raises(ValidationError):
        _input(lines=lines)


async def test_accepted_confirmation_creates_a_draft(erp: FakeERP) -> None:
    confirm = Recorder("accepted")

    out = await create_draft_quotation(erp, _input(), confirm=confirm, client_name="Claude")

    assert out.state == "draft"
    assert out.partner_name == "Azure Interior"
    assert out.already_existed is False
    assert out.attribution_posted is True
    assert len(erp.quotations) == 1
    assert erp.quotations[0].id == out.id


async def test_confirmation_summary_shows_customer_lines_and_estimated_total(
    erp: FakeERP,
) -> None:
    confirm = Recorder("accepted")

    await create_draft_quotation(erp, _input(), confirm=confirm, client_name="Claude")

    (summary,) = confirm.summaries
    assert "Azure Interior" in summary
    assert "Office Chair" in summary
    assert "Office Lamp" in summary
    assert "180.00" in summary  # 2 x 70 + 1 x 40


@pytest.mark.parametrize("answer", ["declined", "unsupported"])
async def test_without_acceptance_nothing_is_written(erp: FakeERP, answer: Confirmation) -> None:
    with pytest.raises(WriteRejectedError):
        await create_draft_quotation(erp, _input(), confirm=Recorder(answer), client_name="Claude")

    assert erp.quotations == []


async def test_client_mode_writes_without_asking(erp: FakeERP) -> None:
    out = await create_draft_quotation(erp, _input(), confirm=None, client_name="Claude")

    assert out.state == "draft"
    assert len(erp.quotations) == 1


async def test_repeated_key_returns_the_existing_draft_without_asking_again(
    erp: FakeERP,
) -> None:
    first = await create_draft_quotation(
        erp, _input(), confirm=Recorder("accepted"), client_name="Claude"
    )
    second_confirm = Recorder("declined")

    second = await create_draft_quotation(
        erp, _input(), confirm=second_confirm, client_name="Claude"
    )

    assert second.id == first.id
    assert second.already_existed is True
    assert second_confirm.summaries == []
    assert len(erp.quotations) == 1


async def test_unknown_partner_fails_before_asking(erp: FakeERP) -> None:
    confirm = Recorder("accepted")

    with pytest.raises(ERPNotFoundError):
        await create_draft_quotation(
            erp, _input(partner_id=99), confirm=confirm, client_name="Claude"
        )

    assert confirm.summaries == []
    assert erp.quotations == []


async def test_unknown_product_fails_before_asking(erp: FakeERP) -> None:
    confirm = Recorder("accepted")
    lines = [{"product_id": 99, "quantity": 1}]

    with pytest.raises(ERPNotFoundError):
        await create_draft_quotation(
            erp, _input(lines=lines), confirm=confirm, client_name="Claude"
        )

    assert confirm.summaries == []
    assert erp.quotations == []


async def test_chatter_note_names_the_user_and_the_client(erp: FakeERP) -> None:
    out = await create_draft_quotation(erp, _input(), confirm=None, client_name="Claude Desktop")

    assert erp.notes[out.id] == "Creado vía MCP por Fake User desde Claude Desktop"


async def test_client_name_is_sanitised_in_the_chatter_note(erp: FakeERP) -> None:
    hostile = "Evil\nclient " + "x" * 200

    out = await create_draft_quotation(erp, _input(), confirm=None, client_name=hostile)

    note = erp.notes[out.id]
    assert "\n" not in note
    assert len(note) < 150


async def test_key_already_used_for_another_partner_is_an_error(erp: FakeERP) -> None:
    other = Partner(2, "Deco Addict", None, None)
    erp = FakeERP([AZURE, other], [], products=[CHAIR, LAMP])
    await create_draft_quotation(erp, _input(), confirm=None, client_name="Claude")

    with pytest.raises(ERPError, match="idempotency_key"):
        await create_draft_quotation(
            erp, _input(partner_id=other.id), confirm=None, client_name="Claude"
        )

    assert len(erp.quotations) == 1
