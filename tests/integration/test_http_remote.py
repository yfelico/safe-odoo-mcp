"""The remote transport against the real Odoo: every token acts with its own Odoo key.

Requires ``docker compose --profile odoo19 up -d`` and ``./docker/init_odoo.sh``.
"""

from pathlib import Path

import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from safe_odoo_mcp.adapters.odoo_json2 import OdooJson2Gateway
from safe_odoo_mcp.auth.crypto import SecretBox, generate_master_key
from safe_odoo_mcp.auth.store import READ, TokenStore
from safe_odoo_mcp.config import Settings
from safe_odoo_mcp.domain.write_policy import WriteMode
from safe_odoo_mcp.http_app import HttpOptions, create_remote_app
from tests.protocol.test_http_server import authorised, running

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

REVOKED_ON_ODOO = "an-api-key-odoo-does-not-know"
STATE_KEY = "0123456789abcdef" * 4


def _app(tmp_path: Path, settings: Settings) -> tuple[TokenStore, object]:
    store = TokenStore(tmp_path / "tokens.db", SecretBox(generate_master_key()))

    def gateway(odoo_api_key: str) -> OdooJson2Gateway:
        return OdooJson2Gateway(url=settings.odoo_url, db=settings.odoo_db, api_key=odoo_api_key)

    app = create_remote_app(
        store, gateway, WriteMode.OFF, state_key=STATE_KEY, options=HttpOptions()
    )
    return store, app


async def test_each_token_acts_with_its_own_odoo_key(tmp_path: Path) -> None:
    settings = Settings()
    store, app = _app(tmp_path, settings)
    good, _ = store.create("mcp_test", settings.odoo_api_key.get_secret_value(), frozenset({READ}))
    stale, _ = store.create("stale", REVOKED_ON_ODOO, frozenset({READ}))
    with running(app) as url:  # type: ignore[arg-type]
        async with Client(
            streamable_http_client(f"{url}/mcp", http_client=authorised(good))
        ) as client:
            found = await client.call_tool("search_partners", {"name": "azure"})
        async with Client(
            streamable_http_client(f"{url}/mcp", http_client=authorised(stale))
        ) as client:
            refused = await client.call_tool("search_partners", {"name": "azure"})

    assert not found.is_error
    assert "Azure Interior" in [p["name"] for p in found.structured_content["partners"]]
    assert refused.is_error
    assert REVOKED_ON_ODOO not in str(refused.content)
