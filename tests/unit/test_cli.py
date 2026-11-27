"""Token administration CLI: secrets are read hidden and shown at most once."""

from pathlib import Path

import pytest

from safe_odoo_mcp.auth.crypto import SecretBox, generate_master_key
from safe_odoo_mcp.auth.store import DRAFT, READ, TokenStore
from safe_odoo_mcp.cli import run_token_command
from safe_odoo_mcp.config import Settings, load_master_key
from safe_odoo_mcp.domain.models import ERPAuthenticationError

ODOO_KEY = "alices-odoo-api-key"


class Harness:
    def __init__(self, tmp_path: Path, *, valid: bool = True) -> None:
        self.store = TokenStore(tmp_path / "tokens.db", SecretBox(generate_master_key()))
        self.out: list[str] = []
        self.validated: list[str] = []
        self.valid = valid

    def read_secret(self, _prompt: str) -> str:
        return ODOO_KEY

    def validate(self, odoo_api_key: str) -> str:
        self.validated.append(odoo_api_key)
        if not self.valid:
            raise ERPAuthenticationError("the API key is invalid or has expired")
        return "Alice (Odoo)"

    def run(self, *argv: str) -> int:
        return run_token_command(
            list(argv),
            store=self.store,
            read_secret=self.read_secret,
            validate=self.validate,
            write=self.out.append,
        )

    @property
    def text(self) -> str:
        return "\n".join(self.out)


@pytest.fixture
def cli(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def test_create_stores_the_user_and_shows_the_token_once(cli: Harness) -> None:
    assert cli.run("create", "--user", "alice") == 0

    [record] = cli.store.list()
    token = next(word for word in cli.text.split() if word.startswith("somcp_"))
    grant = cli.store.lookup(token)
    assert grant is not None
    assert grant.record == record
    assert grant.odoo_api_key == ODOO_KEY
    assert record.scopes == frozenset({READ})  # read-only unless asked
    assert ODOO_KEY not in cli.text
    assert record.token_id in cli.text


def test_create_validates_the_odoo_key_before_storing_anything(tmp_path: Path) -> None:
    cli = Harness(tmp_path, valid=False)

    assert cli.run("create", "--user", "alice") == 1

    assert cli.store.list() == []
    assert cli.validated == [ODOO_KEY]
    assert ODOO_KEY not in cli.text


def test_scopes_are_chosen_by_name(cli: Harness) -> None:
    assert cli.run("create", "--user", "alice", "--scopes", "read,draft") == 0

    assert cli.store.list()[0].scopes == frozenset({READ, DRAFT})


def test_unknown_scopes_are_refused(cli: Harness) -> None:
    assert cli.run("create", "--user", "alice", "--scopes", "read,admin") == 1

    assert cli.store.list() == []
    assert "admin" in cli.text


def test_the_odoo_key_cannot_be_given_as_an_argument(cli: Harness) -> None:
    with pytest.raises(SystemExit):
        cli.run("create", "--user", "alice", "--odoo-api-key", ODOO_KEY)

    assert cli.store.list() == []


def test_list_shows_users_scopes_and_state_but_no_secrets(cli: Harness) -> None:
    cli.run("create", "--user", "alice")
    token = next(word for word in cli.text.split() if word.startswith("somcp_"))
    [record] = cli.store.list()
    cli.out.clear()

    assert cli.run("list") == 0

    assert "alice" in cli.text
    assert record.token_id in cli.text
    assert token not in cli.text
    assert ODOO_KEY not in cli.text


def test_revoke_disables_the_token(cli: Harness) -> None:
    cli.run("create", "--user", "alice")
    token = next(word for word in cli.text.split() if word.startswith("somcp_"))
    [record] = cli.store.list()

    assert cli.run("revoke", record.token_id) == 0

    assert cli.store.lookup(token) is None


def test_revoking_an_unknown_id_fails(cli: Harness) -> None:
    assert cli.run("revoke", "deadbeef") == 1


# --- Master key -----------------------------------------------------------------------------


def test_the_master_key_comes_from_the_environment() -> None:
    key = generate_master_key()

    assert load_master_key(Settings(odoo_mcp_master_key=key)) == key  # type: ignore[arg-type]


def test_the_master_key_can_come_from_a_secret_file(tmp_path: Path) -> None:
    key = generate_master_key()
    file = tmp_path / "master.key"
    file.write_text(key + "\n")

    assert load_master_key(Settings(odoo_mcp_master_key_file=file)) == key


def test_a_missing_master_key_is_an_error_that_names_the_variable() -> None:
    with pytest.raises(ValueError, match="ODOO_MCP_MASTER_KEY"):
        load_master_key(Settings())
