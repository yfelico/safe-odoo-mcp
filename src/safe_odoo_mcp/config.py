"""Settings read from the environment or a local .env file."""

import os

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from safe_odoo_mcp.domain.write_policy import WriteMode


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
