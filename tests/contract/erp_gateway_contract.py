"""Behavioural contract every ERPGateway implementation must satisfy.

The checks are data-independent so the same suite runs against FakeERP (unit)
and against the real Odoo demo database (integration). Subclasses provide a
``gateway`` fixture and the sample-data attributes below.
"""

import uuid
from datetime import date, timedelta

import pytest

from safe_odoo_mcp.domain.models import ERPNotFoundError, GroupBy, QuotationLine
from safe_odoo_mcp.domain.ports import ERPGateway

EMPTY_PERIOD = (date(1990, 1, 1), date(1990, 1, 31))
NO_MATCH_QUERY = "zzz-no-such-partner-zzz"
LARGE_LIMIT = 1000
MISSING_ID = 999_999_999
ATTRIBUTION = "Created via MCP by Contract Test from pytest"


class ERPGatewayContract:
    # Name fragment (lowercase) matching at least two partners.
    partner_query: str
    # Period containing confirmed sales for at least two partners and two products.
    sales_period: tuple[date, date]
    # Name or reference fragment (lowercase) matching at least two saleable products.
    product_query: str
    # Existing sale order name, as stored (e.g. "S00023"), with at least one product line.
    order_name: str
    # Date before which at least one customer invoice is due and unpaid.
    overdue_as_of: date

    def test_search_partners_matches_fragment_ignoring_case(self, gateway: ERPGateway) -> None:
        partners = gateway.search_partners(self.partner_query.upper(), limit=20)

        assert partners
        assert all(self.partner_query in p.name.lower() for p in partners)

    def test_search_partners_respects_limit(self, gateway: ERPGateway) -> None:
        assert len(gateway.search_partners(self.partner_query, limit=1)) == 1

    def test_search_partners_without_match_returns_empty_list(self, gateway: ERPGateway) -> None:
        assert gateway.search_partners(NO_MATCH_QUERY, limit=5) == []

    def test_search_partners_treats_like_wildcards_literally(self, gateway: ERPGateway) -> None:
        assert gateway.search_partners("%", limit=5) == []

    def test_sales_summary_of_empty_period_is_zero(self, gateway: ERPGateway) -> None:
        summary = gateway.sales_summary(*EMPTY_PERIOD, group_by="none", limit=10)

        assert summary.total_untaxed == 0
        assert summary.order_count == 0
        assert summary.groups == ()

    def test_sales_summary_without_grouping_has_no_groups(self, gateway: ERPGateway) -> None:
        summary = gateway.sales_summary(*self.sales_period, group_by="none", limit=10)

        assert summary.total_untaxed > 0
        assert summary.order_count > 0
        assert summary.groups == ()

    @pytest.mark.parametrize("group_by", ["partner", "product"])
    def test_sales_summary_groups_add_up_to_total(
        self, gateway: ERPGateway, group_by: GroupBy
    ) -> None:
        summary = gateway.sales_summary(*self.sales_period, group_by=group_by, limit=LARGE_LIMIT)

        assert len(summary.groups) >= 2
        assert sum(g.total_untaxed for g in summary.groups) == pytest.approx(summary.total_untaxed)

    @pytest.mark.parametrize("group_by", ["partner", "product"])
    def test_sales_summary_groups_are_sorted_desc_and_limited(
        self, gateway: ERPGateway, group_by: GroupBy
    ) -> None:
        summary = gateway.sales_summary(*self.sales_period, group_by=group_by, limit=1)
        full = gateway.sales_summary(*self.sales_period, group_by=group_by, limit=LARGE_LIMIT)

        totals = [g.total_untaxed for g in full.groups]
        assert totals == sorted(totals, reverse=True)
        assert summary.groups == full.groups[:1]
        assert summary.total_untaxed == pytest.approx(full.total_untaxed)

    def test_sales_summary_partner_order_counts_add_up(self, gateway: ERPGateway) -> None:
        summary = gateway.sales_summary(*self.sales_period, group_by="partner", limit=LARGE_LIMIT)

        assert sum(g.order_count for g in summary.groups) == summary.order_count

    def test_ping_is_true_when_reachable(self, gateway: ERPGateway) -> None:
        assert gateway.ping() is True

    def test_search_products_matches_name_or_reference_ignoring_case(
        self, gateway: ERPGateway
    ) -> None:
        products = gateway.search_products(self.product_query.upper(), limit=20)

        assert products
        assert all(
            self.product_query in p.name.lower()
            or self.product_query in (p.default_code or "").lower()
            for p in products
        )

    def test_search_products_respects_limit(self, gateway: ERPGateway) -> None:
        assert len(gateway.search_products(self.product_query, limit=1)) == 1

    def test_search_products_without_match_returns_empty_list(self, gateway: ERPGateway) -> None:
        assert gateway.search_products(NO_MATCH_QUERY, limit=5) == []

    def test_low_stock_products_are_below_their_minimum(self, gateway: ERPGateway) -> None:
        items = gateway.low_stock_products(limit=LARGE_LIMIT)

        assert items
        assert all(item.qty_on_hand < item.min_qty for item in items)

    def test_low_stock_products_sorted_by_shortfall_and_limited(self, gateway: ERPGateway) -> None:
        full = gateway.low_stock_products(limit=LARGE_LIMIT)

        shortfalls = [item.min_qty - item.qty_on_hand for item in full]
        assert shortfalls == sorted(shortfalls, reverse=True)
        assert gateway.low_stock_products(limit=1) == full[:1]

    def test_overdue_invoices_are_unpaid_and_due_before_as_of(self, gateway: ERPGateway) -> None:
        invoices = gateway.overdue_invoices(None, self.overdue_as_of, limit=LARGE_LIMIT)

        assert invoices
        assert all(inv.due_date < self.overdue_as_of for inv in invoices)
        assert all(inv.amount_residual > 0 for inv in invoices)

    def test_overdue_invoices_before_any_due_date_is_empty(self, gateway: ERPGateway) -> None:
        assert gateway.overdue_invoices(None, EMPTY_PERIOD[0], limit=LARGE_LIMIT) == []

    def test_overdue_invoices_are_oldest_first_and_limited(self, gateway: ERPGateway) -> None:
        full = gateway.overdue_invoices(None, self.overdue_as_of, limit=LARGE_LIMIT)

        dues = [inv.due_date for inv in full]
        assert dues == sorted(dues)
        assert gateway.overdue_invoices(None, self.overdue_as_of, limit=1) == full[:1]

    def test_overdue_invoices_filters_by_partner(self, gateway: ERPGateway) -> None:
        first = gateway.overdue_invoices(None, self.overdue_as_of, limit=LARGE_LIMIT)[0]

        mine = gateway.overdue_invoices(first.partner_id, self.overdue_as_of, limit=LARGE_LIMIT)

        assert first in mine
        assert all(inv.partner_id == first.partner_id for inv in mine)

    def test_overdue_totals_cover_every_overdue_invoice(self, gateway: ERPGateway) -> None:
        # The sample data has one currency, so the company-currency total equals the
        # sum of the invoice-currency balances.
        full = gateway.overdue_invoices(None, self.overdue_as_of, limit=LARGE_LIMIT)

        totals = gateway.overdue_totals(None, self.overdue_as_of)

        assert totals.invoice_count == len(full)
        assert totals.total_residual == pytest.approx(sum(inv.amount_residual for inv in full))

    def test_overdue_totals_filter_by_partner(self, gateway: ERPGateway) -> None:
        first = gateway.overdue_invoices(None, self.overdue_as_of, limit=LARGE_LIMIT)[0]
        mine = gateway.overdue_invoices(first.partner_id, self.overdue_as_of, limit=LARGE_LIMIT)

        totals = gateway.overdue_totals(first.partner_id, self.overdue_as_of)

        assert totals.invoice_count == len(mine)
        assert totals.total_residual == pytest.approx(sum(inv.amount_residual for inv in mine))

    def test_overdue_totals_before_any_due_date_are_zero(self, gateway: ERPGateway) -> None:
        totals = gateway.overdue_totals(None, EMPTY_PERIOD[0])

        assert totals.invoice_count == 0
        assert totals.total_residual == 0

    def test_get_sale_order_returns_lines_adding_up_to_untaxed_total(
        self, gateway: ERPGateway
    ) -> None:
        order = gateway.get_sale_order(self.order_name)

        assert order is not None
        assert order.name == self.order_name
        assert order.lines
        assert sum(line.subtotal for line in order.lines) == pytest.approx(order.amount_untaxed)

    def test_get_sale_order_date_is_timezone_aware_utc(self, gateway: ERPGateway) -> None:
        order = gateway.get_sale_order(self.order_name)

        assert order is not None
        assert order.date_order.utcoffset() == timedelta(0)

    def test_get_sale_order_ignores_case(self, gateway: ERPGateway) -> None:
        order = gateway.get_sale_order(self.order_name.lower())

        assert order is not None
        assert order.name == self.order_name

    def test_get_sale_order_unknown_returns_none(self, gateway: ERPGateway) -> None:
        assert gateway.get_sale_order("ZZZ-NO-SUCH-ORDER") is None

    def test_get_sale_order_treats_like_wildcards_literally(self, gateway: ERPGateway) -> None:
        assert gateway.get_sale_order("S%") is None

    # --- controlled writes -------------------------------------------------
    # Every run uses a fresh idempotency key, so the real database is never reused.

    @staticmethod
    def _key() -> str:
        return f"contract-{uuid.uuid4().hex}"

    def _lines(self, gateway: ERPGateway) -> list[QuotationLine]:
        products = gateway.search_products(self.product_query, limit=2)
        return [QuotationLine(p.id, float(i + 1)) for i, p in enumerate(products)]

    def _partner_id(self, gateway: ERPGateway) -> int:
        return gateway.search_partners(self.partner_query, limit=1)[0].id

    def test_current_user_has_a_name(self, gateway: ERPGateway) -> None:
        assert gateway.current_user().strip()

    def test_get_partner_by_id(self, gateway: ERPGateway) -> None:
        partner_id = self._partner_id(gateway)

        partner = gateway.get_partner(partner_id)

        assert partner is not None
        assert partner.id == partner_id

    def test_get_partner_unknown_returns_none(self, gateway: ERPGateway) -> None:
        assert gateway.get_partner(MISSING_ID) is None

    def test_get_products_returns_only_existing_ones(self, gateway: ERPGateway) -> None:
        known = [line.product_id for line in self._lines(gateway)]

        found = gateway.get_products([*known, MISSING_ID])

        assert sorted(p.id for p in found) == sorted(known)

    def test_find_quotation_by_unknown_key_returns_none(self, gateway: ERPGateway) -> None:
        assert gateway.find_quotation_by_key(self._key()) is None

    def test_create_draft_quotation_is_a_draft_for_that_partner(self, gateway: ERPGateway) -> None:
        partner_id = self._partner_id(gateway)

        quotation = gateway.create_draft_quotation(
            partner_id, self._lines(gateway), self._key(), ATTRIBUTION
        )

        assert quotation.created
        assert quotation.state == "draft"
        assert quotation.partner_id == partner_id
        assert quotation.name
        assert quotation.amount_untaxed > 0
        assert quotation.attributed

    def test_create_draft_quotation_with_same_key_returns_the_same_one(
        self, gateway: ERPGateway
    ) -> None:
        key = self._key()
        args = (self._partner_id(gateway), self._lines(gateway), key, ATTRIBUTION)

        first = gateway.create_draft_quotation(*args)
        second = gateway.create_draft_quotation(*args)

        assert second.id == first.id
        assert first.created
        assert not second.created
        assert gateway.find_quotation_by_key(key) == second

    def test_create_draft_quotation_for_unknown_partner_fails(self, gateway: ERPGateway) -> None:
        with pytest.raises(ERPNotFoundError):
            gateway.create_draft_quotation(
                MISSING_ID, self._lines(gateway), self._key(), ATTRIBUTION
            )

    def test_create_draft_quotation_for_unknown_product_fails(self, gateway: ERPGateway) -> None:
        key = self._key()

        with pytest.raises(ERPNotFoundError):
            gateway.create_draft_quotation(
                self._partner_id(gateway), [QuotationLine(MISSING_ID, 1.0)], key, ATTRIBUTION
            )

        assert gateway.find_quotation_by_key(key) is None
