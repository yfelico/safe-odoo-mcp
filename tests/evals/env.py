"""Loading of the eval configuration from .env without touching the Odoo settings."""

from collections.abc import MutableMapping
from pathlib import Path

from dotenv import dotenv_values

# The Odoo settings come from the file ODOO_MCP_ENV_FILE selects. Exported from .env, they
# would override it, and an Odoo 20 run would silently go to the Odoo of .env.
_ODOO_PREFIX = "ODOO_"


def load_provider_keys(path: Path, environ: MutableMapping[str, str]) -> None:
    """Export the provider keys and eval settings of ``path``, never the ``ODOO_*`` ones."""
    for name, value in dotenv_values(path).items():
        if value is None or name.startswith(_ODOO_PREFIX) or name in environ:
            continue
        environ[name] = value
