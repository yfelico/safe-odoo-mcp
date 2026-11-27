"""Bridges the token store to the MCP SDK's bearer authentication."""

from mcp.server.auth.provider import AccessToken
from pydantic import Field, SecretStr

from safe_odoo_mcp.auth.store import TokenStore


class GrantedToken(AccessToken):
    """The SDK's access token plus the Odoo key of its user, which never leaves memory."""

    odoo_api_key: SecretStr = Field(default=SecretStr(""), exclude=True, repr=False)


class StoreTokenVerifier:
    """Looks the bearer token up on every request, so a revocation applies at once."""

    def __init__(self, store: TokenStore) -> None:
        self._store = store

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            grant = self._store.lookup(token)
        except ValueError:  # undecryptable row: treat as no access, never as an error page
            return None
        if grant is None:
            return None
        record = grant.record
        return GrantedToken(
            # The SDK keeps the token on the request; the store never sees it again.
            token="",  # noqa: S106
            client_id=record.token_id,
            subject=record.user,
            scopes=sorted(record.scopes),
            odoo_api_key=SecretStr(grant.odoo_api_key),
        )
