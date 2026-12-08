"""Ports the application depends on. Adapters implement them."""

from collections.abc import Sequence
from datetime import date
from typing import Protocol

from safe_odoo_mcp.domain.models import (
    DraftQuotation,
    GroupBy,
    LowStockItem,
    OverdueInvoice,
    OverdueTotals,
    Partner,
    Product,
    QuotationLine,
    SaleOrderDetail,
    SalesSummary,
)


class ERPGateway(Protocol):
    """Business-level access to the ERP. The only way the tools talk to Odoo."""

    def search_partners(self, name: str, limit: int) -> list[Partner]:
        """Partners whose name contains ``name`` (case-insensitive, literal match)."""
        ...

    def sales_summary(
        self, date_from: date, date_to: date, group_by: GroupBy, limit: int
    ) -> SalesSummary:
        """Confirmed sales between both dates (inclusive, UTC days).

        Groups are sorted by total descending and capped at ``limit``; the
        overall total and order count always cover the whole period.
        """
        ...

    def search_products(self, name: str, limit: int) -> list[Product]:
        """Saleable products whose name or internal reference contains ``name``."""
        ...

    def low_stock_products(self, limit: int) -> list[LowStockItem]:
        """Replenishment rules with on-hand stock below their minimum.

        Sorted by shortfall (minimum minus on hand) descending.
        """
        ...

    def overdue_invoices(
        self, partner_id: int | None, as_of: date, limit: int
    ) -> list[OverdueInvoice]:
        """Posted, unpaid customer invoices due before ``as_of``, oldest due first."""
        ...

    def overdue_totals(self, partner_id: int | None, as_of: date) -> OverdueTotals:
        """Count and balance of all the invoices ``overdue_invoices`` selects, with no limit."""
        ...

    def get_sale_order(self, name: str) -> SaleOrderDetail | None:
        """The order with that exact name (case-insensitive) and its product lines."""
        ...

    def get_partner(self, partner_id: int) -> Partner | None:
        """The partner with that id, or None."""
        ...

    def get_products(self, product_ids: Sequence[int]) -> list[Product]:
        """The products that exist among ``product_ids`` (unknown ids are omitted)."""
        ...

    def current_user(self) -> str:
        """Display name of the Odoo user the credentials belong to."""
        ...

    def find_quotation_by_key(self, idempotency_key: str) -> DraftQuotation | None:
        """The quotation previously created with this key (``created`` is False)."""
        ...

    def create_draft_quotation(
        self,
        partner_id: int,
        lines: Sequence[QuotationLine],
        idempotency_key: str,
        attribution: str,
    ) -> DraftQuotation:
        """Create a draft quotation, or return the one already created with this key.

        Raises ERPNotFoundError if the partner or any product does not exist, before
        writing anything. ``attribution`` is plain text posted to the chatter.
        """
        ...

    def ping(self) -> bool:
        """Whether the ERP answers. Never raises."""
        ...
