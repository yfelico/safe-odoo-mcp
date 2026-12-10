"""In-memory ERPGateway for tests."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta

from safe_odoo_mcp.domain.models import (
    DraftQuotation,
    ERPNotFoundError,
    GroupBy,
    LowStockItem,
    OverdueInvoice,
    OverdueTotals,
    Partner,
    Product,
    QuotationLine,
    SaleOrderDetail,
    SaleOrderLine,
    SalesGroup,
    SalesSummary,
)

CONFIRMED = "sale"
_FIRST_QUOTATION_ID = 1000


@dataclass(frozen=True, slots=True)
class FakeOrderLine:
    product_id: int
    product_name: str
    subtotal: float
    quantity: float = 1.0
    description: str = ""


@dataclass(frozen=True, slots=True)
class FakeSaleOrder:
    id: int
    name: str
    partner_id: int
    partner_name: str
    date_order: datetime  # naive UTC, as Odoo stores it
    state: str
    lines: tuple[FakeOrderLine, ...]


@dataclass(frozen=True, slots=True)
class FakeOrderpoint:
    product_id: int
    product_name: str
    qty_on_hand: float
    qty_forecast: float
    min_qty: float


@dataclass(frozen=True, slots=True)
class FakeInvoice:
    invoice: OverdueInvoice
    move_type: str = "out_invoice"
    state: str = "posted"
    payment_state: str = "not_paid"


@dataclass
class _Bucket:
    name: str = ""
    total: float = 0.0
    order_ids: set[int] = field(default_factory=set)

    def add(self, amount: float, order_id: int) -> None:
        self.total += amount
        self.order_ids.add(order_id)


class FakeERP:
    # One keyword per kind of seeded record.
    def __init__(  # noqa: PLR0913
        self,
        partners: Iterable[Partner],
        orders: Iterable[FakeSaleOrder],
        *,
        products: Iterable[Product] = (),
        orderpoints: Iterable[FakeOrderpoint] = (),
        invoices: Iterable[FakeInvoice] = (),
        reachable: bool = True,
    ) -> None:
        self._partners = list(partners)
        self._orders = list(orders)
        self._products = list(products)
        self._orderpoints = list(orderpoints)
        self._invoices = list(invoices)
        self._reachable = reachable
        # What the controlled writes left behind, for assertions.
        self.quotations: list[DraftQuotation] = []
        self.notes: dict[int, str] = {}
        self._quotation_keys: dict[str, DraftQuotation] = {}

    def search_partners(self, name: str, limit: int) -> list[Partner]:
        needle = name.lower()
        return [p for p in self._partners if needle in p.name.lower()][:limit]

    def sales_summary(
        self, date_from: date, date_to: date, group_by: GroupBy, limit: int
    ) -> SalesSummary:
        start = datetime.combine(date_from, time.min)
        end = datetime.combine(date_to + timedelta(days=1), time.min)
        orders = [o for o in self._orders if o.state == CONFIRMED and start <= o.date_order < end]
        return SalesSummary(
            date_from=date_from,
            date_to=date_to,
            group_by=group_by,
            total_untaxed=sum(line.subtotal for o in orders for line in o.lines),
            order_count=len(orders),
            groups=_group(orders, group_by)[:limit],
        )

    def search_products(self, name: str, limit: int) -> list[Product]:
        needle = name.lower()
        return [
            p
            for p in self._products
            if needle in p.name.lower() or needle in (p.default_code or "").lower()
        ][:limit]

    def low_stock_products(self, limit: int) -> list[LowStockItem]:
        low = [
            LowStockItem(p.product_id, p.product_name, p.qty_on_hand, p.qty_forecast, p.min_qty)
            for p in self._orderpoints
            if p.qty_on_hand < p.min_qty
        ]
        low.sort(key=lambda item: (item.qty_on_hand - item.min_qty, item.product_id))
        return low[:limit]

    def overdue_invoices(
        self, partner_id: int | None, as_of: date, limit: int
    ) -> list[OverdueInvoice]:
        overdue = self._overdue(partner_id, as_of)
        return sorted(overdue, key=lambda inv: (inv.due_date, inv.id))[:limit]

    def overdue_totals(self, partner_id: int | None, as_of: date) -> OverdueTotals:
        # One currency here, so the invoice balance is already the company-currency one.
        overdue = self._overdue(partner_id, as_of)
        return OverdueTotals(len(overdue), sum(inv.amount_residual for inv in overdue))

    def _overdue(self, partner_id: int | None, as_of: date) -> list[OverdueInvoice]:
        return [
            fake.invoice
            for fake in self._invoices
            if fake.move_type == "out_invoice"
            and fake.state == "posted"
            and fake.payment_state in {"not_paid", "partial"}
            and fake.invoice.due_date < as_of
            and partner_id in {None, fake.invoice.partner_id}
        ]

    def get_sale_order(self, name: str) -> SaleOrderDetail | None:
        order = next((o for o in self._orders if o.name.lower() == name.lower()), None)
        if order is None:
            return None
        untaxed = sum(line.subtotal for line in order.lines)
        return SaleOrderDetail(
            id=order.id,
            name=order.name,
            partner_id=order.partner_id,
            partner_name=order.partner_name,
            date_order=order.date_order.replace(tzinfo=UTC),
            state=order.state,
            amount_untaxed=untaxed,
            amount_total=untaxed,
            lines=tuple(
                SaleOrderLine(
                    product_id=line.product_id,
                    product_name=line.product_name,
                    description=line.description or line.product_name,
                    quantity=line.quantity,
                    price_unit=line.subtotal / line.quantity,
                    subtotal=line.subtotal,
                )
                for line in order.lines
            ),
        )

    def get_partner(self, partner_id: int) -> Partner | None:
        return next((p for p in self._partners if p.id == partner_id), None)

    def get_products(self, product_ids: Sequence[int]) -> list[Product]:
        return [p for p in self._products if p.id in set(product_ids)]

    def current_user(self) -> str:
        return "Fake User"

    def find_quotation_by_key(self, idempotency_key: str) -> DraftQuotation | None:
        found = self._quotation_keys.get(idempotency_key)
        return replace(found, created=False) if found else None

    def create_draft_quotation(
        self,
        partner_id: int,
        lines: Sequence[QuotationLine],
        idempotency_key: str,
        attribution: str,
    ) -> DraftQuotation:
        existing = self.find_quotation_by_key(idempotency_key)
        if existing:
            return existing
        partner = self.get_partner(partner_id)
        if partner is None:
            raise ERPNotFoundError("Partner not found")
        prices = {p.id: p.list_price for p in self.get_products([ln.product_id for ln in lines])}
        if any(ln.product_id not in prices for ln in lines):
            raise ERPNotFoundError("Product not found")
        total = sum(prices[ln.product_id] * ln.quantity for ln in lines)
        quotation = DraftQuotation(
            id=_FIRST_QUOTATION_ID + len(self.quotations),
            name=f"S{_FIRST_QUOTATION_ID + len(self.quotations):05d}",
            state="draft",
            partner_id=partner.id,
            partner_name=partner.name,
            amount_untaxed=total,
            amount_total=total,
            created=True,
            attributed=True,
        )
        self.quotations.append(quotation)
        self._quotation_keys[idempotency_key] = quotation
        self.notes[quotation.id] = attribution
        return quotation

    def ping(self) -> bool:
        return self._reachable


def _group(orders: list[FakeSaleOrder], group_by: GroupBy) -> tuple[SalesGroup, ...]:
    if group_by == "none":
        return ()
    buckets: dict[int, _Bucket] = defaultdict(_Bucket)
    for order in orders:
        for line in order.lines:
            key, name = (
                (order.partner_id, order.partner_name)
                if group_by == "partner"
                else (line.product_id, line.product_name)
            )
            buckets[key].name = name
            buckets[key].add(line.subtotal, order.id)
    groups = [
        SalesGroup(
            key_id=key,
            key_name=bucket.name,
            total_untaxed=bucket.total,
            order_count=len(bucket.order_ids),
        )
        for key, bucket in buckets.items()
    ]
    return tuple(sorted(groups, key=lambda g: (-g.total_untaxed, g.key_id)))
