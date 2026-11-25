"""MCP entry point: the only module that knows about the MCP SDK."""

import logging
import sys
from collections.abc import Callable
from datetime import date
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from safe_odoo_mcp.adapters.odoo_json2 import OdooJson2Gateway
from safe_odoo_mcp.audit import audited
from safe_odoo_mcp.config import Settings
from safe_odoo_mcp.domain.models import ERPError, GroupBy
from safe_odoo_mcp.domain.ports import ERPGateway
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


def _run[T: BaseModel](tool: str, work: Callable[[], T], rows: Callable[[T], int]) -> T:
    """Run a tool body with auditing, turning validation and ERP errors into tool errors."""
    with audited(tool) as record:
        try:
            result = work()
        except (ValidationError, ERPError) as err:
            raise _tool_error(err) from err
        record.ok(rows(result))
        return result


def create_server(gateway: ERPGateway) -> MCPServer:
    server = MCPServer("safe-odoo-mcp")

    def register[F: Callable[..., object]](name: str, description: str) -> Callable[[F], F]:
        return server.tool(
            name=name, description=description, annotations=READ_ONLY, structured_output=True
        )

    @register("search_partners", search_partners_tool.DESCRIPTION)
    def search_partners(
        name: Annotated[str, Field(min_length=1, max_length=100)],
        limit: Annotated[int, Field(ge=1, le=search_partners_tool.MAX_LIMIT)] = 5,
    ) -> search_partners_tool.SearchPartnersOutput:
        return _run(
            "search_partners",
            lambda: search_partners_tool.search_partners(
                gateway, search_partners_tool.SearchPartnersInput(name=name, limit=limit)
            ),
            lambda r: len(r.partners),
        )

    @register("search_products", search_products_tool.DESCRIPTION)
    def search_products(
        name: Annotated[str, Field(min_length=1, max_length=100)],
        limit: Annotated[int, Field(ge=1, le=search_products_tool.MAX_LIMIT)] = 5,
    ) -> search_products_tool.SearchProductsOutput:
        return _run(
            "search_products",
            lambda: search_products_tool.search_products(
                gateway, search_products_tool.SearchProductsInput(name=name, limit=limit)
            ),
            lambda r: len(r.products),
        )

    @register("sales_summary", sales_summary_tool.DESCRIPTION)
    def sales_summary(
        date_from: date,
        date_to: date,
        group_by: GroupBy = "none",
        limit: Annotated[int, Field(ge=1, le=sales_summary_tool.MAX_LIMIT)] = 10,
    ) -> sales_summary_tool.SalesSummaryOutput:
        return _run(
            "sales_summary",
            lambda: sales_summary_tool.sales_summary(
                gateway,
                sales_summary_tool.SalesSummaryInput(
                    date_from=date_from, date_to=date_to, group_by=group_by, limit=limit
                ),
            ),
            lambda r: len(r.groups),
        )

    @register("low_stock_products", low_stock_products_tool.DESCRIPTION)
    def low_stock_products(
        limit: Annotated[int, Field(ge=1, le=low_stock_products_tool.MAX_LIMIT)] = 20,
    ) -> low_stock_products_tool.LowStockProductsOutput:
        return _run(
            "low_stock_products",
            lambda: low_stock_products_tool.low_stock_products(
                gateway, low_stock_products_tool.LowStockProductsInput(limit=limit)
            ),
            lambda r: len(r.items),
        )

    @register("overdue_invoices", overdue_invoices_tool.DESCRIPTION)
    def overdue_invoices(
        partner_id: Annotated[int, Field(ge=1)] | None = None,
        limit: Annotated[int, Field(ge=1, le=overdue_invoices_tool.MAX_LIMIT)] = 20,
    ) -> overdue_invoices_tool.OverdueInvoicesOutput:
        return _run(
            "overdue_invoices",
            lambda: overdue_invoices_tool.overdue_invoices(
                gateway,
                overdue_invoices_tool.OverdueInvoicesInput(partner_id=partner_id, limit=limit),
                today=date.today(),
            ),
            lambda r: len(r.invoices),
        )

    @register("get_sale_order", get_sale_order_tool.DESCRIPTION)
    def get_sale_order(
        name: Annotated[str, Field(min_length=1, max_length=64)],
    ) -> get_sale_order_tool.GetSaleOrderOutput:
        return _run(
            "get_sale_order",
            lambda: get_sale_order_tool.get_sale_order(
                gateway, get_sale_order_tool.GetSaleOrderInput(name=name)
            ),
            lambda r: len(r.lines),
        )

    return server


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
    create_server(gateway).run("stdio")


if __name__ == "__main__":
    main()
