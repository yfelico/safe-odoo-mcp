"""Who is calling: the gateway to use, the name for the audit log, and what they may do."""

from collections.abc import Callable
from dataclasses import dataclass

from safe_odoo_mcp.domain.ports import ERPGateway


@dataclass(frozen=True, slots=True)
class Principal:
    gateway: ERPGateway
    user: Callable[[], str | None]
    token_id: str | None = None
    # None means unrestricted (stdio: whoever starts the process owns the Odoo key).
    scopes: frozenset[str] | None = None

    def may(self, scope: str) -> bool:
        return self.scopes is None or scope in self.scopes


type PrincipalProvider = Callable[[], Principal]
