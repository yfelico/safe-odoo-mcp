"""Remote transport: Streamable HTTP behind a per-user bearer token.

Every request is authenticated against the token store (so revoking a token applies at
once), rate limited per token, and served with the gateway of that token's Odoo user.
"""

import json
import time
from collections import defaultdict, deque
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass, field
from typing import Any

from mcp.server.auth.middleware.auth_context import auth_context_var, get_access_token
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.request_state import RequestStateSecurity
from mcp.server.transport_security import TransportSecuritySettings
from starlette.authentication import AuthCredentials
from starlette.types import ASGIApp, Receive, Scope, Send

from safe_odoo_mcp.auth.principal import Principal, PrincipalProvider
from safe_odoo_mcp.auth.store import TokenStore
from safe_odoo_mcp.auth.verifier import GrantedToken, StoreTokenVerifier
from safe_odoo_mcp.domain.ports import ERPGateway
from safe_odoo_mcp.domain.write_policy import WriteMode
from safe_odoo_mcp.server import create_server

HEALTH_PATH = "/healthz"
BEARER_PREFIX = "bearer "
RATE_WINDOW_SECONDS = 60.0
HTTP_OK = 200
HTTP_UNAUTHORIZED = 401
HTTP_TOO_MANY_REQUESTS = 429
DEFAULT_MAX_BODY_BYTES = 1_000_000

type GatewayFactory = Callable[[str], ERPGateway]


@dataclass(frozen=True, slots=True)
class HttpOptions:
    allowed_hosts: list[str] = field(default_factory=lambda: ["127.0.0.1:*", "localhost:*"])
    allowed_origins: list[str] = field(default_factory=list)
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    rate_limit_per_minute: int = 60
    # Stateless HTTP keeps no session in memory; elicitation then relies on the sealed
    # request state of protocol 2026-07-28 instead of a session back-channel.
    stateless: bool = False


class RateLimiter:
    """Sliding window of requests per key."""

    def __init__(
        self,
        limit: int,
        window_seconds: float = RATE_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if limit < 1:
            raise ValueError("The rate limit must be at least 1")
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._hits: defaultdict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = self._clock()
        hits = self._hits[key]
        while hits and now - hits[0] >= self._window:
            hits.popleft()
        if len(hits) >= self._limit:
            return False
        hits.append(now)
        return True


class BearerGate:
    """ASGI wrapper: authenticates, rate limits and exposes the caller to the SDK."""

    def __init__(self, app: ASGIApp, verifier: StoreTokenVerifier, limiter: RateLimiter) -> None:
        self._app = app
        self._verifier = verifier
        self._limiter = limiter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # lifespan: the SDK app starts its session manager
            await self._app(scope, receive, send)
            return
        if scope["path"] == HEALTH_PATH:
            await _respond(send, HTTP_OK, b"ok", b"text/plain")
            return
        token = await self._authenticate(scope)
        if token is None:
            await _respond(
                send,
                HTTP_UNAUTHORIZED,
                json.dumps({"error": "invalid_token"}).encode(),
                b"application/json",
                [(b"www-authenticate", b'Bearer error="invalid_token"')],
            )
            return
        if not self._limiter.allow(token.client_id):
            await _respond(
                send,
                HTTP_TOO_MANY_REQUESTS,
                json.dumps({"error": "rate_limited"}).encode(),
                b"application/json",
                [(b"retry-after", str(int(RATE_WINDOW_SECONDS)).encode())],
            )
            return
        user = AuthenticatedUser(token)
        scope["user"] = user
        scope["auth"] = AuthCredentials(token.scopes)
        reset = auth_context_var.set(user)
        try:
            await self._app(scope, receive, send)
        finally:
            auth_context_var.reset(reset)

    async def _authenticate(self, scope: MutableMapping[str, Any]) -> GrantedToken | None:
        header = next(
            (v.decode("latin-1") for k, v in scope["headers"] if k == b"authorization"), ""
        )
        if not header.lower().startswith(BEARER_PREFIX):
            return None
        granted = await self._verifier.verify_token(header[len(BEARER_PREFIX) :].strip())
        return granted if isinstance(granted, GrantedToken) else None


async def _respond(
    send: Send,
    status: int,
    body: bytes,
    content_type: bytes,
    extra: list[tuple[bytes, bytes]] | None = None,
) -> None:
    headers = [(b"content-type", content_type), (b"content-length", str(len(body)).encode())]
    await send(
        {"type": "http.response.start", "status": status, "headers": headers + (extra or [])}
    )
    await send({"type": "http.response.body", "body": body})


def _principals(gateways: GatewayFactory) -> PrincipalProvider:
    def provider() -> Principal:
        token = get_access_token()
        if not isinstance(token, GrantedToken):
            raise ToolError("Not authenticated")
        return Principal(
            gateways(token.odoo_api_key.get_secret_value()),
            lambda: token.subject,
            token.client_id,
            frozenset(token.scopes),
        )

    return provider


def create_remote_app(
    store: TokenStore,
    gateways: GatewayFactory,
    write_mode: WriteMode,
    *,
    state_key: str,
    options: HttpOptions,
) -> ASGIApp:
    server = create_server(
        write_mode=write_mode,
        principals=_principals(gateways),
        request_state_security=RequestStateSecurity(keys=[state_key]),
    )
    app = server.streamable_http_app(
        stateless_http=options.stateless,
        max_request_body_size=options.max_body_bytes,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=options.allowed_hosts,
            allowed_origins=options.allowed_origins,
        ),
    )
    return BearerGate(app, StoreTokenVerifier(store), RateLimiter(options.rate_limit_per_minute))
