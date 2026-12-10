"""ERPGateway implementation over Odoo's JSON-2 API (``POST /json/2/<model>/<method>``)."""

import html
import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Self, cast

import httpx

from safe_odoo_mcp.config import Settings
from safe_odoo_mcp.domain.models import (
    DraftQuotation,
    ERPAuthenticationError,
    ERPError,
    ERPNotFoundError,
    ERPPermissionError,
    ERPUnavailableError,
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
    UnsupportedVersionError,
)

logger = logging.getLogger(__name__)

MIN_MAJOR_VERSION = 19
DEFAULT_TIMEOUT_SECONDS = 10.0
HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_SERVER_ERROR = 500

PARTNER_MODEL = "res.partner"
PARTNER_FIELDS = ["id", "name", "email", "city"]
PRODUCT_MODEL = "product.product"
PRODUCT_FIELDS = ["id", "display_name", "default_code", "lst_price", "uom_id"]
ORDERPOINT_MODEL = "stock.warehouse.orderpoint"
ORDERPOINT_FIELDS = ["product_id", "qty_on_hand", "qty_forecast", "product_min_qty"]
INVOICE_MODEL = "account.move"
INVOICE_FIELDS = [
    "id",
    "name",
    "commercial_partner_id",
    "invoice_date_due",
    "amount_residual",
    "amount_total",
]
SALE_ORDER_FIELDS = [
    "id",
    "name",
    "partner_id",
    "date_order",
    "state",
    "amount_untaxed",
    "amount_total",
]
SALE_ORDER_LINE_FIELDS = ["product_id", "name", "product_uom_qty", "price_unit", "price_subtotal"]
ODOO_DATE_FORMAT = "%Y-%m-%d"
SALE_ORDER_MODEL = "sale.order"
SALE_ORDER_LINE_MODEL = "sale.order.line"
ODOO_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
ORDER_TOTAL = "amount_untaxed:sum"
LINE_TOTAL = "price_subtotal:sum"
COUNT = "__count"
# Signed balance is in company currency, so invoices in different currencies add up.
RESIDUAL_TOTAL = "amount_residual_signed:sum"
DISTINCT_ORDERS = "order_id:count_distinct"
ORIGIN_PREFIX = "mcp:"  # marks quotations created through this server
MANY2ONE_LENGTH = 2  # Odoo many2one values are [id, display_name]

type Record = dict[str, object]


class OdooJson2Gateway:
    def __init__(
        self,
        *,
        url: str,
        db: str,
        api_key: str,
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = url.rstrip("/")
        self._db = db
        self._api_key = api_key
        self._client = client or httpx.Client(timeout=timeout)

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            url=settings.odoo_url,
            db=settings.odoo_db,
            api_key=settings.odoo_api_key.get_secret_value(),
            timeout=settings.odoo_timeout_seconds,
        )

    def check_version(self) -> int:
        """Major version of the server; raises if it is older than Odoo 19."""
        try:
            response = self._client.get(f"{self._base_url}/web/version")
        except httpx.HTTPError as err:
            raise ERPUnavailableError("Odoo is unreachable") from err
        _raise_for_status(response)
        info = _json(response)
        version_info = info.get("version_info") if isinstance(info, dict) else None
        major = version_info[0] if isinstance(version_info, list) and version_info else None
        if isinstance(major, bool) or not isinstance(major, int):
            raise ERPError("Odoo did not report its version")
        if major < MIN_MAJOR_VERSION:
            raise UnsupportedVersionError(
                f"Odoo {major} is not supported: Odoo {MIN_MAJOR_VERSION} or later is required"
            )
        return major

    def search_partners(self, name: str, limit: int) -> list[Partner]:
        rows = self._call(
            PARTNER_MODEL,
            "search_read",
            domain=[["name", "ilike", _escape_like(name)]],
            fields=PARTNER_FIELDS,
            limit=limit,
        )
        return [_partner(row) for row in _records(rows)]

    def sales_summary(
        self, date_from: date, date_to: date, group_by: GroupBy, limit: int
    ) -> SalesSummary:
        domain = _confirmed_orders_domain(date_from, date_to)
        overall = _records(
            self._call(
                SALE_ORDER_MODEL,
                "formatted_read_group",
                domain=domain,
                groupby=[],
                aggregates=[ORDER_TOTAL, COUNT],
            )
        )
        # An empty period yields one row with a count of 0 and a total of False.
        total, count = (
            (_amount(overall[0], ORDER_TOTAL), _int(overall[0], COUNT)) if overall else (0.0, 0)
        )
        groups = () if group_by == "none" else self._groups(group_by, domain, limit)
        return SalesSummary(
            date_from=date_from,
            date_to=date_to,
            group_by=group_by,
            total_untaxed=total,
            order_count=count,
            groups=groups,
        )

    def _groups(
        self, group_by: GroupBy, order_domain: list[list[object]], limit: int
    ) -> tuple[SalesGroup, ...]:
        if group_by == "partner":
            model, domain, field = SALE_ORDER_MODEL, order_domain, "partner_id"
            aggregates, total_key, count_key = [ORDER_TOTAL, COUNT], ORDER_TOTAL, COUNT
        else:
            # sale.order has no product field, so products are grouped on order lines.
            model, field = SALE_ORDER_LINE_MODEL, "product_id"
            domain = [[f"order_id.{leaf[0]}", *leaf[1:]] for leaf in order_domain]
            domain.append([field, "!=", False])
            aggregates, total_key, count_key = (
                [LINE_TOTAL, DISTINCT_ORDERS],
                LINE_TOTAL,
                DISTINCT_ORDERS,
            )
        rows = _records(
            self._call(
                model,
                "formatted_read_group",
                domain=domain,
                groupby=[field],
                aggregates=aggregates,
                order=f"{total_key} desc",
                limit=limit,
            )
        )
        groups: list[SalesGroup] = []
        for row in rows:
            key_id, key_name = _many2one(row, field)
            groups.append(
                SalesGroup(
                    key_id=key_id,
                    key_name=key_name,
                    total_untaxed=_amount(row, total_key),
                    order_count=_int(row, count_key),
                )
            )
        return tuple(groups)

    def search_products(self, name: str, limit: int) -> list[Product]:
        escaped = _escape_like(name)
        domain: list[object] = [
            "&",
            ["sale_ok", "=", True],
            "|",
            ["name", "ilike", escaped],
            ["default_code", "ilike", escaped],
        ]
        rows = self._call(
            PRODUCT_MODEL, "search_read", domain=domain, fields=PRODUCT_FIELDS, limit=limit
        )
        return [_product(row) for row in _records(rows)]

    def low_stock_products(self, limit: int) -> list[LowStockItem]:
        # qty_on_hand is computed (not stored), so the filter runs here, not in Odoo.
        rows = self._call(ORDERPOINT_MODEL, "search_read", domain=[], fields=ORDERPOINT_FIELDS)
        items = [_low_stock_item(row) for row in _records(rows)]
        low = [item for item in items if item.qty_on_hand < item.min_qty]
        low.sort(key=lambda item: (item.qty_on_hand - item.min_qty, item.product_id))
        return low[:limit]

    def overdue_invoices(
        self, partner_id: int | None, as_of: date, limit: int
    ) -> list[OverdueInvoice]:
        rows = self._call(
            INVOICE_MODEL,
            "search_read",
            domain=_overdue_domain(partner_id, as_of),
            fields=INVOICE_FIELDS,
            order="invoice_date_due asc, id asc",
            limit=limit,
        )
        return [_overdue_invoice(row) for row in _records(rows)]

    def overdue_totals(self, partner_id: int | None, as_of: date) -> OverdueTotals:
        rows = _records(
            self._call(
                INVOICE_MODEL,
                "formatted_read_group",
                domain=_overdue_domain(partner_id, as_of),
                groupby=[],
                aggregates=[RESIDUAL_TOTAL, COUNT],
            )
        )
        # No invoices yields one row with a count of 0 and a sum of False.
        if not rows:
            return OverdueTotals(0, 0.0)
        return OverdueTotals(_int(rows[0], COUNT), _amount(rows[0], RESIDUAL_TOTAL))

    def get_sale_order(self, name: str) -> SaleOrderDetail | None:
        orders = _records(
            self._call(
                SALE_ORDER_MODEL,
                "search_read",
                domain=[["name", "=ilike", _escape_like(name)]],
                fields=SALE_ORDER_FIELDS,
                limit=1,
            )
        )
        if not orders:
            return None
        order = orders[0]
        order_id = _int(order, "id")
        lines = _records(
            self._call(
                SALE_ORDER_LINE_MODEL,
                "search_read",
                # display_type marks section and note lines, which carry no product.
                domain=[["order_id", "=", order_id], ["display_type", "=", False]],
                fields=SALE_ORDER_LINE_FIELDS,
                order="sequence, id",
            )
        )
        partner_id, partner_name = _many2one(order, "partner_id")
        return SaleOrderDetail(
            id=order_id,
            name=_str(order, "name"),
            partner_id=partner_id,
            partner_name=partner_name,
            date_order=_datetime(order, "date_order"),
            state=_str(order, "state"),
            amount_untaxed=_amount(order, "amount_untaxed"),
            amount_total=_amount(order, "amount_total"),
            lines=tuple(_sale_order_line(row) for row in lines),
        )

    def get_partner(self, partner_id: int) -> Partner | None:
        rows = _records(
            self._call(
                PARTNER_MODEL,
                "search_read",
                domain=[["id", "=", partner_id]],
                fields=PARTNER_FIELDS,
                limit=1,
            )
        )
        return _partner(rows[0]) if rows else None

    def get_products(self, product_ids: Sequence[int]) -> list[Product]:
        rows = self._call(
            PRODUCT_MODEL,
            "search_read",
            domain=[["id", "in", list(product_ids)], ["sale_ok", "=", True]],
            fields=PRODUCT_FIELDS,
        )
        return [_product(row) for row in _records(rows)]

    def current_user(self) -> str:
        context = self._call("res.users", "context_get")
        uid = context.get("uid") if isinstance(context, dict) else None
        if isinstance(uid, bool) or not isinstance(uid, int):
            raise ERPError("Odoo did not report the current user")
        rows = _records(
            self._call(
                "res.users", "search_read", domain=[["id", "=", uid]], fields=["name"], limit=1
            )
        )
        if not rows:
            raise ERPError("Odoo did not return the current user")
        return _str(rows[0], "name")

    def find_quotation_by_key(self, idempotency_key: str) -> DraftQuotation | None:
        # The key lives in "origin" (Source Document): there is no custom field to use.
        rows = _records(
            self._call(
                SALE_ORDER_MODEL,
                "search_read",
                domain=[["origin", "=", f"{ORIGIN_PREFIX}{idempotency_key}"]],
                fields=SALE_ORDER_FIELDS,
                limit=1,
            )
        )
        return _quotation(rows[0], created=False, attributed=True) if rows else None

    def create_draft_quotation(
        self,
        partner_id: int,
        lines: Sequence[QuotationLine],
        idempotency_key: str,
        attribution: str,
    ) -> DraftQuotation:
        existing = self.find_quotation_by_key(idempotency_key)
        if existing is not None:
            return existing
        if self.get_partner(partner_id) is None:
            raise ERPNotFoundError("Partner not found")
        found = {p.id for p in self.get_products([line.product_id for line in lines])}
        if any(line.product_id not in found for line in lines):
            raise ERPNotFoundError("Product not found")

        # Not retried on failure: a retry could not tell whether the first call got through.
        created = self._call(
            SALE_ORDER_MODEL,
            "create",
            vals_list=[
                {
                    "partner_id": partner_id,
                    "origin": f"{ORIGIN_PREFIX}{idempotency_key}",
                    "order_line": [
                        [0, 0, {"product_id": line.product_id, "product_uom_qty": line.quantity}]
                        for line in lines
                    ],
                }
            ],
        )
        if not (isinstance(created, list) and len(created) == 1 and isinstance(created[0], int)):
            raise ERPError("Odoo did not return the new quotation id")
        order_id = created[0]

        attributed = self._post_note(order_id, attribution)
        rows = _records(
            self._call(
                SALE_ORDER_MODEL,
                "search_read",
                domain=[["id", "=", order_id]],
                fields=SALE_ORDER_FIELDS,
                limit=1,
            )
        )
        if not rows:
            raise ERPError("Odoo did not return the new quotation")
        return _quotation(rows[0], created=True, attributed=attributed)

    def _post_note(self, order_id: int, text: str) -> bool:
        """Internal chatter note. The draft already exists, so failure is reported, not raised."""
        try:
            self._call(
                SALE_ORDER_MODEL,
                "message_post",
                ids=[order_id],
                body=html.escape(text),
                message_type="comment",
                subtype_xmlid="mail.mt_note",
            )
        except ERPError:
            logger.warning("Could not post the attribution note on quotation %s", order_id)
            return False
        return True

    def ping(self) -> bool:
        try:
            self._client.get(f"{self._base_url}/web/version").raise_for_status()
        except httpx.HTTPError:
            logger.warning("Odoo did not answer the version check")
            return False
        return True

    def _call(self, model: str, method: str, **kwargs: object) -> object:
        try:
            response = self._client.post(
                f"{self._base_url}/json/2/{model}/{method}",
                headers={
                    "Authorization": f"bearer {self._api_key}",
                    "X-Odoo-Database": self._db,
                },
                json=kwargs,
            )
        except httpx.HTTPError as err:
            raise ERPUnavailableError("Odoo is unreachable") from err
        _raise_for_status(response)
        return _json(response)


def _raise_for_status(response: httpx.Response) -> None:
    # The body is never included: Odoo error messages may embed record data.
    status = response.status_code
    if status == HTTP_UNAUTHORIZED:
        raise ERPAuthenticationError("The Odoo API key is invalid or has expired")
    if status == HTTP_FORBIDDEN:
        raise ERPPermissionError("The Odoo user is not allowed to do this")
    if status == HTTP_NOT_FOUND:
        raise ERPNotFoundError("Odoo could not find the requested model or method")
    if status >= HTTP_SERVER_ERROR:
        raise ERPUnavailableError(f"Odoo failed to process the request (HTTP {status})")
    if status >= httpx.codes.BAD_REQUEST:
        raise ERPError(f"Odoo rejected the request (HTTP {status})")


def _json(response: httpx.Response) -> object:
    try:
        return cast(object, response.json())
    except ValueError as err:
        raise ERPError("Odoo returned a response that is not JSON") from err


def _confirmed_orders_domain(date_from: date, date_to: date) -> list[list[object]]:
    # date_order is stored in UTC; the end date is inclusive.
    start = datetime.combine(date_from, time.min).strftime(ODOO_DATETIME_FORMAT)
    end = datetime.combine(date_to + timedelta(days=1), time.min).strftime(ODOO_DATETIME_FORMAT)
    return [
        ["state", "=", "sale"],
        ["date_order", ">=", start],
        ["date_order", "<", end],
    ]


def _escape_like(value: str) -> str:
    # ilike treats % and _ as wildcards; Odoo uses backslash as the escape character.
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _records(value: object) -> list[Record]:
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ERPError("Unexpected response shape from Odoo")
    return cast(list[Record], value)


def _int(row: Record, key: str) -> int:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ERPError(f"Expected an integer in field {key!r}")
    return value


def _str(row: Record, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str):
        raise ERPError(f"Expected text in field {key!r}")
    return value


def _optional_str(row: Record, key: str) -> str | None:
    # Odoo returns False for empty fields.
    value = row.get(key)
    return value if isinstance(value, str) else None


def _partner(row: Record) -> Partner:
    return Partner(
        id=_int(row, "id"),
        name=_str(row, "name"),
        email=_optional_str(row, "email"),
        city=_optional_str(row, "city"),
    )


def _amount(row: Record, key: str) -> float:
    value = row.get(key)
    if isinstance(value, bool):  # False: empty aggregate
        return 0.0
    if not isinstance(value, int | float):
        raise ERPError(f"Expected a number in field {key!r}")
    return float(value)


def _many2one(row: Record, key: str) -> tuple[int, str]:
    value = row.get(key)
    if not (
        isinstance(value, list)
        and len(value) == MANY2ONE_LENGTH
        and isinstance(value[0], int)
        and isinstance(value[1], str)
    ):
        raise ERPError(f"Expected [id, name] in field {key!r}")
    return value[0], value[1]


def _product(row: Record) -> Product:
    return Product(
        id=_int(row, "id"),
        name=_str(row, "display_name"),
        default_code=_optional_str(row, "default_code"),
        list_price=_amount(row, "lst_price"),
        uom=_many2one(row, "uom_id")[1],
    )


def _quotation(row: Record, *, created: bool, attributed: bool) -> DraftQuotation:
    partner_id, partner_name = _many2one(row, "partner_id")
    return DraftQuotation(
        id=_int(row, "id"),
        name=_str(row, "name"),
        state=_str(row, "state"),
        partner_id=partner_id,
        partner_name=partner_name,
        amount_untaxed=_amount(row, "amount_untaxed"),
        amount_total=_amount(row, "amount_total"),
        created=created,
        attributed=attributed,
    )


def _low_stock_item(row: Record) -> LowStockItem:
    product_id, product_name = _many2one(row, "product_id")
    return LowStockItem(
        product_id=product_id,
        product_name=product_name,
        qty_on_hand=_amount(row, "qty_on_hand"),
        qty_forecast=_amount(row, "qty_forecast"),
        min_qty=_amount(row, "product_min_qty"),
    )


def _overdue_domain(partner_id: int | None, as_of: date) -> list[list[object]]:
    domain: list[list[object]] = [
        ["move_type", "=", "out_invoice"],
        ["state", "=", "posted"],
        ["payment_state", "in", ["not_paid", "partial"]],
        ["invoice_date_due", "<", as_of.strftime(ODOO_DATE_FORMAT)],
    ]
    if partner_id is not None:
        # child_of also matches invoices addressed to the customer's contacts.
        domain.append(["partner_id", "child_of", partner_id])
    return domain


def _overdue_invoice(row: Record) -> OverdueInvoice:
    partner_id, partner_name = _many2one(row, "commercial_partner_id")
    return OverdueInvoice(
        id=_int(row, "id"),
        name=_str(row, "name"),
        partner_id=partner_id,
        partner_name=partner_name,
        due_date=_date(row, "invoice_date_due"),
        amount_residual=_amount(row, "amount_residual"),
        amount_total=_amount(row, "amount_total"),
    )


def _sale_order_line(row: Record) -> SaleOrderLine:
    product_id, product_name = _many2one(row, "product_id")
    return SaleOrderLine(
        product_id=product_id,
        product_name=product_name,
        description=_str(row, "name"),
        quantity=_amount(row, "product_uom_qty"),
        price_unit=_amount(row, "price_unit"),
        subtotal=_amount(row, "price_subtotal"),
    )


def _date(row: Record, key: str) -> date:
    try:
        return datetime.strptime(_str(row, key), ODOO_DATE_FORMAT).date()  # noqa: DTZ007
    except ValueError as err:
        raise ERPError(f"Expected a date in field {key!r}") from err


def _datetime(row: Record, key: str) -> datetime:
    # Odoo stores and sends datetimes in UTC without an offset.
    try:
        naive = datetime.strptime(_str(row, key), ODOO_DATETIME_FORMAT)  # noqa: DTZ007
        return naive.replace(tzinfo=UTC)
    except ValueError as err:
        raise ERPError(f"Expected a datetime in field {key!r}") from err
