"""ERPGateway implementation over Odoo's JSON-2 API (``POST /json/2/<model>/<method>``)."""

import logging
from datetime import date, datetime, time, timedelta
from typing import Self, cast

import httpx

from safe_odoo_mcp.config import Settings
from safe_odoo_mcp.domain.models import (
    ERPAuthenticationError,
    ERPError,
    ERPNotFoundError,
    ERPPermissionError,
    ERPUnavailableError,
    GroupBy,
    Partner,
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
SALE_ORDER_MODEL = "sale.order"
SALE_ORDER_LINE_MODEL = "sale.order.line"
ODOO_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
ORDER_TOTAL = "amount_untaxed:sum"
LINE_TOTAL = "price_subtotal:sum"
COUNT = "__count"
DISTINCT_ORDERS = "order_id:count_distinct"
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
