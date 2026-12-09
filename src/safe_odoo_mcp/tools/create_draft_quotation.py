"""create_draft_quotation: the only write. Creates a quotation in draft, nothing more."""

import re
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from safe_odoo_mcp.domain.models import (
    DraftQuotation,
    ERPError,
    ERPNotFoundError,
    Product,
    QuotationLine,
)
from safe_odoo_mcp.domain.ports import ERPGateway
from safe_odoo_mcp.domain.write_policy import Confirmer, WriteRejectedError

MAX_LINES = 50
MAX_QUANTITY = 100_000
MAX_NAME_LENGTH = 64

TITLE = "Create draft quotation"

DESCRIPTION = (
    "Create a DRAFT quotation in Odoo for a customer. It never confirms the order, "
    "sends anything or posts invoices. Find `partner_id` and each `product_id` first with "
    "search_partners and search_products. `idempotency_key` (8-64 letters, digits, '-' or '_') "
    "identifies this request: retrying with the same key returns the existing draft instead "
    "of creating another one, so generate one key per quotation and reuse it on retries. "
    "The user may be asked to confirm before anything is written."
)


class QuotationLineInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: int = Field(ge=1)
    quantity: float = Field(gt=0, le=MAX_QUANTITY)


class CreateDraftQuotationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    partner_id: int = Field(ge=1)
    lines: Annotated[list[QuotationLineInput], Field(min_length=1, max_length=MAX_LINES)]
    idempotency_key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,64}$")]

    @field_validator("lines")
    @classmethod
    def _no_repeated_products(cls, lines: list[QuotationLineInput]) -> list[QuotationLineInput]:
        ids = [line.product_id for line in lines]
        if len(set(ids)) != len(ids):
            raise ValueError("each product may appear only once; add up the quantities")
        return lines


class CreateDraftQuotationOutput(BaseModel):
    id: int
    name: str
    state: str
    partner_id: int
    partner_name: str
    amount_untaxed: float
    amount_total: float
    already_existed: bool
    attribution_posted: bool


@dataclass(frozen=True, slots=True)
class Preparation:
    """What is known before writing: the draft this key already produced, or what to confirm."""

    existing: DraftQuotation | None
    summary: str


def prepare(gateway: ERPGateway, params: CreateDraftQuotationInput) -> Preparation:
    """Read-only checks shared by every write mode. Raises if the request cannot succeed."""
    existing = gateway.find_quotation_by_key(params.idempotency_key)
    if existing is not None:
        if existing.partner_id != params.partner_id:
            raise ERPError("idempotency_key was already used for a different customer")
        return Preparation(existing, "")

    partner = gateway.get_partner(params.partner_id)
    if partner is None:
        raise ERPNotFoundError(f"Partner {params.partner_id} not found")
    products = {p.id: p for p in gateway.get_products([ln.product_id for ln in params.lines])}
    missing = [ln.product_id for ln in params.lines if ln.product_id not in products]
    if missing:
        raise ERPNotFoundError(f"Product(s) not found: {missing}")
    return Preparation(None, _summary(partner.name, params, products))


async def create_draft_quotation(
    gateway: ERPGateway,
    params: CreateDraftQuotationInput,
    *,
    confirm: Confirmer | None,
    client_name: str,
) -> CreateDraftQuotationOutput:
    """Create the draft. ``confirm`` is None when the MCP client does the asking."""
    preparation = prepare(gateway, params)
    if preparation.existing is not None:
        return _output(preparation.existing)

    if confirm is not None:
        decision = await confirm(preparation.summary)
        if decision != "accepted":
            raise WriteRejectedError(
                "The client cannot ask the user for confirmation (MCP elicitation is "
                "not supported), so nothing was written."
                if decision == "unsupported"
                else "The user did not confirm the quotation; nothing was written."
            )

    attribution = f"Creado vía MCP por {_clean(gateway.current_user())} desde {_clean(client_name)}"
    quotation = gateway.create_draft_quotation(
        params.partner_id,
        [QuotationLine(ln.product_id, ln.quantity) for ln in params.lines],
        params.idempotency_key,
        attribution,
    )
    return _output(quotation)


def _output(quotation: DraftQuotation) -> CreateDraftQuotationOutput:
    return CreateDraftQuotationOutput(
        id=quotation.id,
        name=quotation.name,
        state=quotation.state,
        partner_id=quotation.partner_id,
        partner_name=quotation.partner_name,
        amount_untaxed=quotation.amount_untaxed,
        amount_total=quotation.amount_total,
        already_existed=not quotation.created,
        attribution_posted=quotation.attributed,
    )


def _summary(
    partner_name: str, params: CreateDraftQuotationInput, products: dict[int, Product]
) -> str:
    rows = [
        f"- {ln.quantity:g} x {products[ln.product_id].name} "
        f"@ {products[ln.product_id].list_price:.2f}"
        for ln in params.lines
    ]
    total = sum(products[ln.product_id].list_price * ln.quantity for ln in params.lines)
    return "\n".join(
        [
            f"Create a DRAFT quotation for {partner_name}?",
            *rows,
            f"Estimated total (list prices, before taxes and discounts): {total:.2f}",
        ]
    )


def _clean(text: str) -> str:
    """One short line: the text comes from the client or from Odoo, so it is not trusted."""
    return re.sub(r"\s+", " ", text).strip()[:MAX_NAME_LENGTH]
