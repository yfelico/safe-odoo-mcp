"""Settings read from the environment or a local .env file."""

import os
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    # Safe default; the write policy itself arrives in phase 3.
    odoo_mcp_write_mode: Literal["off", "elicitation", "client"] = "off"
