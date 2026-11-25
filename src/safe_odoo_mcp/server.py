"""MCP entry point: the only module that knows about the MCP SDK."""

import logging
import sys
from datetime import date
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from safe_odoo_mcp.adapters.odoo_json2 import OdooJson2Gateway
from safe_odoo_mcp.audit import audited
from safe_odoo_mcp.config import Settings
from safe_odoo_mcp.domain.models import ERPError, GroupBy
from safe_odoo_mcp.domain.ports import ERPGateway
from safe_odoo_mcp.tools import sales_summary as sales_summary_tool
from safe_odoo_mcp.tools import search_partners as search_partners_tool
from safe_odoo_mcp.tools.sales_summary import SalesSummaryInput, SalesSummaryOutput
from safe_odoo_mcp.tools.search_partners import SearchPartnersInput, SearchPartnersOutput

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)


def create_server(gateway: ERPGateway) -> MCPServer:
    server = MCPServer("safe-odoo-mcp")

    @server.tool(
        name="search_partners",
        description=search_partners_tool.DESCRIPTION,
        annotations=READ_ONLY,
        structured_output=True,
    )
    def search_partners(
        name: Annotated[str, Field(min_length=1, max_length=100)],
        limit: Annotated[int, Field(ge=1, le=search_partners_tool.MAX_LIMIT)] = 5,
    ) -> SearchPartnersOutput:
        with audited("search_partners") as record:
            try:
                params = SearchPartnersInput(name=name, limit=limit)
                result = search_partners_tool.search_partners(gateway, params)
            except (ValidationError, ERPError) as err:
                raise _tool_error(err) from err
            record.ok(len(result.partners))
            return result

    @server.tool(
        name="sales_summary",
        description=sales_summary_tool.DESCRIPTION,
        annotations=READ_ONLY,
        structured_output=True,
    )
    def sales_summary(
        date_from: date,
        date_to: date,
        group_by: GroupBy = "none",
        limit: Annotated[int, Field(ge=1, le=sales_summary_tool.MAX_LIMIT)] = 10,
    ) -> SalesSummaryOutput:
        with audited("sales_summary") as record:
            try:
                params = SalesSummaryInput.model_validate(
                    {
                        "date_from": date_from,
                        "date_to": date_to,
                        "group_by": group_by,
                        "limit": limit,
                    }
                )
                result = sales_summary_tool.sales_summary(gateway, params)
            except (ValidationError, ERPError) as err:
                raise _tool_error(err) from err
            record.ok(len(result.groups))
            return result

    return server


def _tool_error(err: ValidationError | ERPError) -> ToolError:
    # Messages never carry arguments or Odoo bodies: ValidationError is reduced to field+reason.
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
