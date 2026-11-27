"""The remote transport: Streamable HTTP with one bearer token per user."""

import json
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.session import ClientRequestContext
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ElicitRequestParams, ElicitResult
from starlette.types import ASGIApp

from safe_odoo_mcp.adapters.fake_erp import FakeERP
from safe_odoo_mcp.auth.crypto import SecretBox, generate_master_key
from safe_odoo_mcp.auth.store import DRAFT, READ, TokenStore
from safe_odoo_mcp.domain.models import Partner, Product
from safe_odoo_mcp.domain.ports import ERPGateway
from safe_odoo_mcp.domain.write_policy import WriteMode
from safe_odoo_mcp.http_app import HttpOptions, create_remote_app

pytestmark = pytest.mark.anyio

ALICE_KEY = "alice-odoo-key"
BOB_KEY = "bob-odoo-key"
ALICE_PARTNER = Partner(1, "Azure Interior", "azure@example.com", "Fremont")
BOB_PARTNER = Partner(2, "Deco Addict", "deco@example.com", "Antwerp")
CHAIR = Product(10, "Office Chair", "FURN_7777", 70.0, "Units")
STATE_KEY = "0123456789abcdef" * 4  # the SDK demands at least 32 bytes


@contextmanager
def running(app: ASGIApp) -> Iterator[str]:
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the test server did not start"
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


class Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.store = TokenStore(tmp_path / "tokens.db", SecretBox(generate_master_key()))
        self.erps = {
            ALICE_KEY: FakeERP([ALICE_PARTNER], [], products=[CHAIR]),
            BOB_KEY: FakeERP([BOB_PARTNER], [], products=[CHAIR]),
        }

    def gateway(self, odoo_api_key: str) -> ERPGateway:
        return self.erps[odoo_api_key]

    def app(
        self,
        write_mode: WriteMode = WriteMode.OFF,
        options: HttpOptions | None = None,
    ) -> ASGIApp:
        return create_remote_app(
            self.store,
            self.gateway,
            write_mode,
            state_key=STATE_KEY,
            options=options or HttpOptions(),
        )


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def authorised(token: str) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"})


def mcp_client(url: str, token: str, **kwargs: object) -> Client:
    transport = streamable_http_client(f"{url}/mcp", http_client=authorised(token))
    return Client(transport, **kwargs)  # type: ignore[arg-type]


# --- Authentication -------------------------------------------------------------------------


def test_requests_without_a_valid_token_get_401_and_no_detail(setup: Setup) -> None:
    _, revoked = setup.store.create("carol", "x", frozenset({READ}))
    setup.store.revoke(revoked.token_id)
    with running(setup.app()) as url:
        missing = httpx.post(f"{url}/mcp", json={})
        garbage = httpx.post(f"{url}/mcp", json={}, headers={"Authorization": "Bearer nonsense"})
        wrong_scheme = httpx.post(f"{url}/mcp", json={}, headers={"Authorization": "Basic abc"})

    for response in (missing, garbage, wrong_scheme):
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Bearer")
        assert "nonsense" not in response.text
        assert "token" not in response.text.lower() or "invalid" in response.text.lower()


def test_a_revoked_token_stops_working_immediately(setup: Setup) -> None:
    token, record = setup.store.create("alice", ALICE_KEY, frozenset({READ}))
    with running(setup.app()) as url:
        headers = {"Authorization": f"Bearer {token}"}
        before = httpx.post(f"{url}/mcp", json={}, headers=headers)
        setup.store.revoke(record.token_id)
        after = httpx.post(f"{url}/mcp", json={}, headers=headers)

    assert before.status_code != 401
    assert after.status_code == 401


def test_the_health_check_needs_no_token_and_says_nothing_else(setup: Setup) -> None:
    with running(setup.app()) as url:
        response = httpx.get(f"{url}/healthz")

    assert response.status_code == 200
    assert response.text == "ok"


# --- Transport security ---------------------------------------------------------------------


def test_an_unexpected_host_header_is_rejected(setup: Setup) -> None:
    token, _ = setup.store.create("alice", ALICE_KEY, frozenset({READ}))
    with running(setup.app(options=HttpOptions(allowed_hosts=["mcp.example.com"]))) as url:
        response = httpx.post(
            f"{url}/mcp", json={}, headers={"Authorization": f"Bearer {token}", "Host": "evil.test"}
        )

    assert response.status_code in (400, 421)


def test_an_unexpected_origin_is_rejected(setup: Setup) -> None:
    token, _ = setup.store.create("alice", ALICE_KEY, frozenset({READ}))
    options = HttpOptions(
        allowed_hosts=["127.0.0.1:*"], allowed_origins=["https://app.example.com"]
    )
    with running(setup.app(options=options)) as url:
        response = httpx.post(
            f"{url}/mcp",
            json={},
            headers={"Authorization": f"Bearer {token}", "Origin": "https://evil.test"},
        )

    assert response.status_code in (400, 403)


def test_an_oversized_request_is_rejected(setup: Setup) -> None:
    token, _ = setup.store.create("alice", ALICE_KEY, frozenset({READ}))
    with running(setup.app(options=HttpOptions(max_body_bytes=1000))) as url:
        response = httpx.post(
            f"{url}/mcp",
            content=b"x" * 5000,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )

    assert response.status_code == 413


def test_each_token_has_its_own_request_budget(setup: Setup) -> None:
    alice, _ = setup.store.create("alice", ALICE_KEY, frozenset({READ}))
    bob, _ = setup.store.create("bob", BOB_KEY, frozenset({READ}))
    with running(setup.app(options=HttpOptions(rate_limit_per_minute=3))) as url:
        statuses = [
            httpx.post(
                f"{url}/mcp", json={}, headers={"Authorization": f"Bearer {alice}"}
            ).status_code
            for _ in range(5)
        ]
        bobs = httpx.post(f"{url}/mcp", json={}, headers={"Authorization": f"Bearer {bob}"})

    assert statuses[:3] != [429] * 3
    assert statuses[3:] == [429, 429]
    assert bobs.status_code != 429


# --- Per-user isolation ---------------------------------------------------------------------


async def test_each_token_sees_only_its_own_users_data(setup: Setup) -> None:
    alice, _ = setup.store.create("alice", ALICE_KEY, frozenset({READ}))
    bob, _ = setup.store.create("bob", BOB_KEY, frozenset({READ}))
    with running(setup.app()) as url:
        async with mcp_client(url, alice) as client:
            seen_by_alice = await client.call_tool("search_partners", {"name": "e"})
        async with mcp_client(url, bob) as client:
            seen_by_bob = await client.call_tool("search_partners", {"name": "e"})

    alice_names = [p["name"] for p in seen_by_alice.structured_content["partners"]]
    bob_names = [p["name"] for p in seen_by_bob.structured_content["partners"]]
    assert alice_names == ["Azure Interior"]
    assert bob_names == ["Deco Addict"]


async def test_the_audit_log_names_the_token_and_never_a_secret(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    token, record = setup.store.create("alice", ALICE_KEY, frozenset({READ}))
    caplog.set_level(logging.INFO)
    with running(setup.app()) as url:
        async with mcp_client(url, token) as client:
            await client.call_tool("search_partners", {"name": "Azure"})

    lines = [json.loads(r.message) for r in caplog.records if r.name == "safe_odoo_mcp.audit"]
    assert lines[-1]["token_id"] == record.token_id
    assert lines[-1]["user"] == "alice"
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert token not in everything
    assert ALICE_KEY not in everything


# --- Writing --------------------------------------------------------------------------------

ARGS = {
    "partner_id": ALICE_PARTNER.id,
    "lines": [{"product_id": CHAIR.id, "quantity": 2}],
    "idempotency_key": "quote-0001-abcdef",
}


class Accept:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def __call__(
        self, context: ClientRequestContext, params: ElicitRequestParams
    ) -> ElicitResult:
        self.messages.append(params.message)
        return ElicitResult(action="accept", content={"confirm": True})


async def test_a_token_without_the_draft_scope_cannot_write_and_is_not_asked(
    setup: Setup,
) -> None:
    token, _ = setup.store.create("alice", ALICE_KEY, frozenset({READ}))
    ask = Accept()
    with running(setup.app(WriteMode.ELICITATION)) as url:
        async with mcp_client(url, token, elicitation_callback=ask) as client:
            result = await client.call_tool("create_draft_quotation", ARGS)

    assert result.is_error
    assert setup.erps[ALICE_KEY].quotations == []
    assert ask.messages == []


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_token_with_the_draft_scope_writes_after_the_user_confirms(
    setup: Setup, mode: str
) -> None:
    token, _ = setup.store.create("alice", ALICE_KEY, frozenset({READ, DRAFT}))
    ask = Accept()
    with running(setup.app(WriteMode.ELICITATION)) as url:
        async with mcp_client(url, token, elicitation_callback=ask, mode=mode) as client:
            result = await client.call_tool("create_draft_quotation", ARGS)

    assert not result.is_error
    assert len(ask.messages) == 1
    erp = setup.erps[ALICE_KEY]
    assert len(erp.quotations) == 1
    assert setup.erps[BOB_KEY].quotations == []
    assert any(n.startswith("Creado vía MCP por Fake User") for n in erp.notes.values())


async def test_the_scope_does_not_override_a_read_only_server(setup: Setup) -> None:
    token, _ = setup.store.create("alice", ALICE_KEY, frozenset({READ, DRAFT}))
    with running(setup.app(WriteMode.OFF)) as url:
        async with mcp_client(url, token) as client:
            names = {t.name for t in (await client.list_tools()).tools}

    assert "create_draft_quotation" not in names
