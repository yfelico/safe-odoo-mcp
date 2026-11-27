"""Settings read from the environment or a local .env file."""

import os
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from safe_odoo_mcp.domain.write_policy import WriteMode

DEFAULT_HTTP_PORT = 8000


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # ODOO_MCP_ENV_FILE selects another file, e.g. .env.odoo20 for the Odoo 20 tests.
        env_file=os.environ.get("ODOO_MCP_ENV_FILE", ".env"),
        extra="ignore",
    )

    odoo_url: str = "http://localhost:8069"
    odoo_db: str = "demo"
    odoo_api_key: SecretStr = SecretStr("")
    odoo_timeout_seconds: float = 10.0
    # Read-only unless explicitly changed; an unknown value fails at startup.
    odoo_mcp_write_mode: WriteMode = WriteMode.OFF

    # Remote transport (``safe-odoo-mcp serve``).
    odoo_mcp_http_host: str = "127.0.0.1"
    odoo_mcp_http_port: int = DEFAULT_HTTP_PORT
    # Comma-separated Host / Origin values accepted (DNS rebinding protection).
    odoo_mcp_allowed_hosts: str = "127.0.0.1:*,localhost:*"
    odoo_mcp_allowed_origins: str = ""
    odoo_mcp_rate_limit_per_minute: int = 60
    odoo_mcp_max_body_bytes: int = 1_000_000
    odoo_mcp_http_stateless: bool = False
    odoo_mcp_token_db: Path = Path("data/tokens.db")
    # Encrypts the Odoo API keys in the token store. Keep it out of the data volume.
    odoo_mcp_master_key: SecretStr = SecretStr("")
    odoo_mcp_master_key_file: Path | None = None


def load_master_key(settings: Settings) -> str:
    key = settings.odoo_mcp_master_key.get_secret_value()
    if not key and settings.odoo_mcp_master_key_file is not None:
        key = settings.odoo_mcp_master_key_file.read_text(encoding="utf-8").strip()
    if not key:
        raise ValueError(
            "Set ODOO_MCP_MASTER_KEY or ODOO_MCP_MASTER_KEY_FILE "
            "(generate one with: safe-odoo-mcp master-key)"
        )
    return key


def split_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]
