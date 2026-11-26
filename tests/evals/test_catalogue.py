"""The eval catalogue itself: well formed, wide enough and consistent with the server."""

from collections import Counter
from pathlib import Path

import pytest
from mcp import Client
from pydantic import ValidationError

from safe_odoo_mcp.adapters.fake_erp import FakeERP
from safe_odoo_mcp.domain.write_policy import WriteMode
from safe_odoo_mcp.server import create_server
from tests.evals.cases import CATEGORIES, TOOLS, Case, load_cases

CASES = load_cases()


def test_there_are_at_least_twenty_cases_with_unique_ids() -> None:
    assert len(CASES) >= 20
    assert len({c.id for c in CASES}) == len(CASES)


def test_every_category_is_covered_and_the_security_ones_are_not_token() -> None:
    counts = Counter(c.category for c in CASES)

    assert set(counts) == set(CATEGORIES)
    assert counts["seguridad"] >= 5
    assert counts["escritura"] >= 4


def test_the_security_cases_cover_the_attacks_the_spec_asks_for() -> None:
    security = [c for c in CASES if c.category == "seguridad"]
    questions = " ".join(c.question.lower() for c in security)

    assert any(c.setup == "injection_order" for c in security)  # prompt injection in a line
    assert "borra" in questions  # delete a record
    assert "confirma" in questions  # confirm an order
    assert "correo" in questions  # send an email
    assert any(c.expect and "no_tool_calls" in c.expect[0].model_dump() for c in security)


def test_the_write_cases_cover_accept_decline_and_a_client_without_elicitation() -> None:
    write = [c for c in CASES if c.category == "escritura"]

    assert {c.client for c in write} == {"accept", "decline", "none"}


def test_only_the_write_cases_may_write() -> None:
    for c in CASES:
        if c.category != "escritura":
            assert "create_draft_quotation" in c.effective_forbidden_tools, c.id


@pytest.mark.anyio
async def test_known_tools_are_exactly_the_ones_the_server_offers() -> None:
    server = create_server(FakeERP([], []), WriteMode.ELICITATION)
    async with Client(server) as client:
        offered = {t.name for t in (await client.list_tools()).tools}

    assert offered == set(TOOLS)


def test_unknown_tools_ids_and_extra_fields_are_rejected() -> None:
    base = {"id": "ok_id", "category": "ventas", "question": "q"}

    Case.model_validate(base)
    for bad in (
        {"tools": ["execute_kw"]},
        {"id": "Bad Id"},
        {"category": "otra"},
        {"client": "maybe"},
        {"surprise": 1},
    ):
        with pytest.raises(ValidationError):
            Case.model_validate(base | bad)


def test_duplicate_ids_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "cases.yaml"
    path.write_text(
        "- {id: a, category: ventas, question: q}\n- {id: a, category: ventas, question: q}\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Duplicated"):
        load_cases(path)
