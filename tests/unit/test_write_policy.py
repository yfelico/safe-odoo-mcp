"""WriteMode parsing: unknown values must never fall back to a writing mode."""

import pytest
from pydantic import ValidationError

from safe_odoo_mcp.config import Settings
from safe_odoo_mcp.domain.write_policy import WriteMode


def test_default_mode_is_off() -> None:
    assert Settings(_env_file=None).odoo_mcp_write_mode is WriteMode.OFF  # type: ignore[call-arg]


@pytest.mark.parametrize("value", ["off", "elicitation", "client"])
def test_known_modes_are_accepted(value: str) -> None:
    settings = Settings(_env_file=None, odoo_mcp_write_mode=value)  # type: ignore[call-arg]

    assert settings.odoo_mcp_write_mode is WriteMode(value)


@pytest.mark.parametrize("value", ["on", "ELICITATION ", "write", ""])
def test_unknown_mode_fails_at_startup(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, odoo_mcp_write_mode=value)  # type: ignore[call-arg]
