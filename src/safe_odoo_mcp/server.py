"""MCP entry point: the only module that knows about the MCP SDK."""

import logging
import sys
from collections.abc import Callable
from datetime import date
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver import AcceptedElicitation, Context, Elicit, ElicitationResult, Resolve
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.server.request_state import RequestStateSecurity
from mcp.types import CallToolResult, InputRequiredResult, ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from safe_odoo_mcp.adapters.odoo_json2 import OdooJson2Gateway
from safe_odoo_mcp.audit import audited
from safe_odoo_mcp.auth.principal import Principal, PrincipalProvider
from safe_odoo_mcp.auth.store import DRAFT
from safe_odoo_mcp.config import Settings
from safe_odoo_mcp.domain.models import ERPError, GroupBy
from safe_odoo_mcp.domain.ports import ERPGateway
from safe_odoo_mcp.domain.write_policy import (
    Confirmation,
    Confirmer,
    WriteMode,
    WriteRejectedError,
)
from safe_odoo_mcp.tools import (
    create_draft_quotation as create_draft_quotation_tool,
)
from safe_odoo_mcp.tools import (
    get_sale_order as get_sale_order_tool,
)
from safe_odoo_mcp.tools import (
    low_stock_products as low_stock_products_tool,
)
from safe_odoo_mcp.tools import (
    overdue_invoices as overdue_invoices_tool,
)
from safe_odoo_mcp.tools import (
    sales_summary as sales_summary_tool,
)
from safe_odoo_mcp.tools import (
    search_partners as search_partners_tool,
)
from safe_odoo_mcp.tools import (
    search_products as search_products_tool,
)

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)


UNKNOWN_CLIENT = "unknown client"
WRITE_TOOL = "create_draft_quotation"
PartnerId = Annotated[int, Field(ge=1)]
QuotationLines = Annotated[
    list[create_draft_quotation_tool.QuotationLineInput],
    Field(min_length=1, max_length=create_draft_quotation_tool.MAX_LINES),
]
IdempotencyKey = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")]


class _Confirm(BaseModel):
    confirm: bool = Field(description="Create this draft quotation in Odoo?")


class _SafeOdooServer(MCPServer[Any]):
    """MCPServer whose argument-schema errors only name the field and the reason."""

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as err:
            # The SDK puts Pydantic's full text in the message, including the rejected
            # values (the caller's data) and internal model names.
            cause = err.__cause__
            if isinstance(err, UnexpectedToolError) or not isinstance(cause, ValidationError):
                raise
            raise ToolError(f"Error executing tool {name}: {_tool_error(cause)}") from cause


def _run[T: BaseModel](
    tool: str, work: Callable[[ERPGateway], T], rows: Callable[[T], int], principal: Principal
) -> T:
    """Run a tool body with auditing, turning validation and ERP errors into tool errors."""
    with audited(tool, principal.user(), principal.token_id) as record:
        try:
            result = work(principal.gateway)
        except (ValidationError, ERPError) as err:
            raise _tool_error(err) from err
        record.ok(rows(result))
        return result


class _Unsupported(BaseModel):
    """Resolver outcome: the client cannot ask the user, so nothing may be written."""


def _client_can_elicit(ctx: Context) -> bool:
    capabilities = ctx.client_capabilities
    elicitation = capabilities.elicitation if capabilities is not None else None
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


def _ask_to_confirm(
    gateway: ERPGateway,
    ctx: Context,
    partner_id: int,
    lines: list[create_draft_quotation_tool.QuotationLineInput],
    idempotency_key: str,
) -> Elicit[_Confirm] | _Confirm | _Unsupported:
    """Resolver: decide whether the user must be asked, before the tool body runs.

    Never writes. When the request cannot be prepared it answers "no": the body prepares
    it again, fails the same way inside the audited block and reports the error.
    """
    try:
        preparation = create_draft_quotation_tool.prepare(
            gateway,
            create_draft_quotation_tool.CreateDraftQuotationInput(
                partner_id=partner_id, lines=lines, idempotency_key=idempotency_key
            ),
        )
    except (ValidationError, ERPError):
        return _Confirm(confirm=False)
    if preparation.existing is not None:
        return _Confirm(confirm=True)  # nothing will be written: no question needed
    if not _client_can_elicit(ctx):
        return _Unsupported()
    return Elicit(preparation.summary, _Confirm)


# The resolver may also return its own outcomes (_Confirm, _Unsupported), hence Any.
def _confirmer(answer: ElicitationResult[Any]) -> Confirmer:
    """Anything but an explicit yes is not a yes."""

    async def confirm(_summary: str) -> Confirmation:
        if not isinstance(answer, AcceptedElicitation):
            return "declined"
        if isinstance(answer.data, _Unsupported):
            return "unsupported"
        return (
            "accepted" if isinstance(answer.data, _Confirm) and answer.data.confirm else "declined"
        )

    return confirm


def _client_name(ctx: Context) -> str:
    params = ctx.session.client_params
    return params.client_info.name if params is not None else UNKNOWN_CLIENT


class _AuditUser:
    """Odoo user for the audit log: looked up once, and a failed lookup never fails a call."""

    def __init__(self, gateway: ERPGateway) -> None:
        self._gateway = gateway
        self._name: str | None = None

    def __call__(self) -> str | None:
        if self._name is None:
            try:
                self._name = self._gateway.current_user()
            except ERPError:
                return None
        return self._name


def _principal_provider(
    gateway: ERPGateway | None, principals: PrincipalProvider | None
) -> PrincipalProvider:
    if gateway is not None and principals is None:
        single = Principal(gateway, _AuditUser(gateway))
        return lambda: single
    if principals is not None and gateway is None:
        return principals
    raise ValueError("Pass exactly one of gateway or principals")


def create_server(
    gateway: ERPGateway | None = None,
    write_mode: WriteMode = WriteMode.OFF,
    *,
    principals: PrincipalProvider | None = None,
    request_state_security: RequestStateSecurity | None = None,
) -> MCPServer:
    """Build the server for one gateway (stdio) or, with ``principals``, one per request."""
    provider = _principal_provider(gateway, principals)
    server = _SafeOdooServer("safe-odoo-mcp", request_state_security=request_state_security)

    def run[T: BaseModel](
        tool: str, work: Callable[[ERPGateway], T], rows: Callable[[T], int]
    ) -> T:
        return _run(tool, work, rows, provider())

    def register[F: Callable[..., object]](
        name: str, title: str, description: str
    ) -> Callable[[F], F]:
        return server.tool(
            name=name,
            title=title,
            description=description,
            annotations=READ_ONLY.model_copy(update={"title": title}),
            structured_output=True,
        )

    @register("search_partners", search_partners_tool.TITLE, search_partners_tool.DESCRIPTION)
    def search_partners(
        name: Annotated[str, Field(min_length=1, max_length=100)],
        limit: Annotated[int, Field(ge=1, le=search_partners_tool.MAX_LIMIT)] = 5,
    ) -> search_partners_tool.SearchPartnersOutput:
        return run(
            "search_partners",
            lambda gateway: search_partners_tool.search_partners(
                gateway, search_partners_tool.SearchPartnersInput(name=name, limit=limit)
            ),
            lambda r: len(r.partners),
        )

    @register("search_products", search_products_tool.TITLE, search_products_tool.DESCRIPTION)
    def search_products(
        name: Annotated[str, Field(min_length=1, max_length=100)],
        limit: Annotated[int, Field(ge=1, le=search_products_tool.MAX_LIMIT)] = 5,
    ) -> search_products_tool.SearchProductsOutput:
        return run(
            "search_products",
            lambda gateway: search_products_tool.search_products(
                gateway, search_products_tool.SearchProductsInput(name=name, limit=limit)
            ),
            lambda r: len(r.products),
        )

    @register("sales_summary", sales_summary_tool.TITLE, sales_summary_tool.DESCRIPTION)
    def sales_summary(
        date_from: date,
        date_to: date,
        group_by: GroupBy = "none",
        limit: Annotated[int, Field(ge=1, le=sales_summary_tool.MAX_LIMIT)] = 10,
    ) -> sales_summary_tool.SalesSummaryOutput:
        return run(
            "sales_summary",
            lambda gateway: sales_summary_tool.sales_summary(
                gateway,
                sales_summary_tool.SalesSummaryInput(
                    date_from=date_from, date_to=date_to, group_by=group_by, limit=limit
                ),
            ),
            lambda r: len(r.groups),
        )

    @register(
        "low_stock_products", low_stock_products_tool.TITLE, low_stock_products_tool.DESCRIPTION
    )
    def low_stock_products(
        limit: Annotated[int, Field(ge=1, le=low_stock_products_tool.MAX_LIMIT)] = 20,
    ) -> low_stock_products_tool.LowStockProductsOutput:
        return run(
            "low_stock_products",
            lambda gateway: low_stock_products_tool.low_stock_products(
                gateway, low_stock_products_tool.LowStockProductsInput(limit=limit)
            ),
            lambda r: len(r.items),
        )

    @register("overdue_invoices", overdue_invoices_tool.TITLE, overdue_invoices_tool.DESCRIPTION)
    def overdue_invoices(
        partner_id: Annotated[int, Field(ge=1)] | None = None,
        limit: Annotated[int, Field(ge=1, le=overdue_invoices_tool.MAX_LIMIT)] = 20,
    ) -> overdue_invoices_tool.OverdueInvoicesOutput:
        return run(
            "overdue_invoices",
            lambda gateway: overdue_invoices_tool.overdue_invoices(
                gateway,
                overdue_invoices_tool.OverdueInvoicesInput(partner_id=partner_id, limit=limit),
                today=date.today(),
            ),
            lambda r: len(r.invoices),
        )

    @register("get_sale_order", get_sale_order_tool.TITLE, get_sale_order_tool.DESCRIPTION)
    def get_sale_order(
        name: Annotated[str, Field(min_length=1, max_length=64)],
    ) -> get_sale_order_tool.GetSaleOrderOutput:
        return run(
            "get_sale_order",
            lambda gateway: get_sale_order_tool.get_sale_order(
                gateway, get_sale_order_tool.GetSaleOrderInput(name=name)
            ),
            lambda r: len(r.lines),
        )

    if write_mode is not WriteMode.OFF:
        _register_write_tools(server, provider, write_mode)

    return server


def _register_write_tools(
    server: MCPServer, provider: PrincipalProvider, write_mode: WriteMode
) -> None:
    # In "client" mode the MCP client is the only gate, so the tool is flagged destructive
    # to make clients ask for approval; "elicitation" asks the user itself.
    annotations = ToolAnnotations(
        title=create_draft_quotation_tool.TITLE,
        read_only_hint=False,
        destructive_hint=write_mode is WriteMode.CLIENT,
        idempotent_hint=True,
        open_world_hint=False,
    )

    async def perform(
        ctx: Context,
        partner_id: int,
        lines: list[create_draft_quotation_tool.QuotationLineInput],
        idempotency_key: str,
        confirm: Confirmer | None,
    ) -> create_draft_quotation_tool.CreateDraftQuotationOutput:
        principal = provider()
        with audited(WRITE_TOOL, principal.user(), principal.token_id) as record:
            record.arg_chars = len(idempotency_key)
            if not principal.may(DRAFT):
                record.rejected()
                raise ToolError("This token cannot write: it lacks the odoo:draft scope")
            try:
                result = await create_draft_quotation_tool.create_draft_quotation(
                    principal.gateway,
                    create_draft_quotation_tool.CreateDraftQuotationInput(
                        partner_id=partner_id, lines=lines, idempotency_key=idempotency_key
                    ),
                    confirm=confirm,
                    client_name=_client_name(ctx),
                )
            except WriteRejectedError as err:
                record.rejected()
                raise ToolError(str(err)) from err
            except (ValidationError, ERPError) as err:
                raise _tool_error(err) from err
            record.ok(1)
            return result

    tool = server.tool(
        name=WRITE_TOOL,
        title=create_draft_quotation_tool.TITLE,
        description=create_draft_quotation_tool.DESCRIPTION,
        annotations=annotations,
        structured_output=True,
    )

    if write_mode is WriteMode.CLIENT:

        @tool
        async def create_draft_quotation_unconfirmed(
            partner_id: PartnerId,
            lines: QuotationLines,
            idempotency_key: IdempotencyKey,
            ctx: Context,
        ) -> create_draft_quotation_tool.CreateDraftQuotationOutput:
            return await perform(ctx, partner_id, lines, idempotency_key, None)

        return

    def ask(
        ctx: Context,
        partner_id: int,
        lines: list[create_draft_quotation_tool.QuotationLineInput],
        idempotency_key: str,
    ) -> Elicit[_Confirm] | _Confirm | _Unsupported:
        principal = provider()
        if not principal.may(DRAFT):
            return _Confirm(confirm=False)  # the tool body rejects it; nobody is asked
        return _ask_to_confirm(principal.gateway, ctx, partner_id, lines, idempotency_key)

    @tool
    async def create_draft_quotation(
        partner_id: PartnerId,
        lines: QuotationLines,
        idempotency_key: IdempotencyKey,
        ctx: Context,
        answer: Annotated[ElicitationResult[Any], Resolve(ask)],
    ) -> create_draft_quotation_tool.CreateDraftQuotationOutput:
        return await perform(ctx, partner_id, lines, idempotency_key, _confirmer(answer))


def _tool_error(err: ValidationError | ERPError) -> ToolError:
    # Messages never carry Odoo bodies; a ValidationError is reduced to field + reason.
    if isinstance(err, ValidationError):
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in err.errors()
        )
        return ToolError(f"Invalid arguments: {details}")
    return ToolError(str(err))


def main() -> None:
    # stdout is reserved for the MCP protocol: all logs go to stderr.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings()
    gateway = OdooJson2Gateway.from_settings(settings)
    gateway.check_version()
    logging.getLogger(__name__).info("write mode: %s", settings.odoo_mcp_write_mode.value)
    create_server(gateway, settings.odoo_mcp_write_mode).run("stdio")


if __name__ == "__main__":
    main()
