"""Token store: tokens are kept only as hashes and Odoo API keys only encrypted."""

import sqlite3
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from safe_odoo_mcp.auth.crypto import SecretBox, generate_master_key
from safe_odoo_mcp.auth.store import DRAFT, READ, TokenStore

ODOO_KEY = "odoo-api-key-very-secret"


@pytest.fixture
def box() -> SecretBox:
    return SecretBox(generate_master_key())


@pytest.fixture
def store(tmp_path: Path, box: SecretBox) -> TokenStore:
    return TokenStore(tmp_path / "tokens.db", box)


def test_secret_box_round_trips_and_does_not_leak_the_plaintext(box: SecretBox) -> None:
    sealed = box.encrypt(ODOO_KEY)

    assert ODOO_KEY not in sealed
    assert box.decrypt(sealed) == ODOO_KEY


def test_secret_box_rejects_data_sealed_with_another_key(box: SecretBox) -> None:
    other = SecretBox(Fernet.generate_key().decode())

    with pytest.raises(ValueError, match="master key"):
        other.decrypt(box.encrypt(ODOO_KEY))


def test_secret_box_rejects_a_malformed_master_key() -> None:
    with pytest.raises(ValueError, match="master key"):
        SecretBox("not-a-fernet-key")


def test_a_created_token_resolves_to_its_user_scopes_and_odoo_key(store: TokenStore) -> None:
    token, record = store.create("alice", ODOO_KEY, frozenset({READ}))

    grant = store.lookup(token)

    assert token.startswith("somcp_")
    assert grant is not None
    assert grant.record == record
    assert grant.record.user == "alice"
    assert grant.record.scopes == frozenset({READ})
    assert grant.odoo_api_key == ODOO_KEY


def test_tokens_are_unique_and_long(store: TokenStore) -> None:
    first, _ = store.create("alice", ODOO_KEY, frozenset({READ}))
    second, _ = store.create("alice", ODOO_KEY, frozenset({READ}))

    assert first != second
    assert len(first) >= 40


def test_unknown_and_malformed_tokens_do_not_resolve(store: TokenStore) -> None:
    store.create("alice", ODOO_KEY, frozenset({READ}))

    assert store.lookup("somcp_unknown") is None
    assert store.lookup("") is None


def test_the_database_holds_neither_the_token_nor_the_odoo_key(
    store: TokenStore, tmp_path: Path
) -> None:
    token, _ = store.create("alice", ODOO_KEY, frozenset({READ}))

    raw = (tmp_path / "tokens.db").read_bytes()

    assert token.encode() not in raw
    assert ODOO_KEY.encode() not in raw
    with sqlite3.connect(tmp_path / "tokens.db") as db:
        dump = "\n".join(db.iterdump())
    assert token not in dump
    assert ODOO_KEY not in dump


def test_a_revoked_token_no_longer_resolves(store: TokenStore) -> None:
    token, record = store.create("alice", ODOO_KEY, frozenset({READ}))

    assert store.revoke(record.token_id) is True

    assert store.lookup(token) is None


def test_revoking_twice_or_an_unknown_id_reports_false(store: TokenStore) -> None:
    _, record = store.create("alice", ODOO_KEY, frozenset({READ}))

    assert store.revoke(record.token_id) is True
    assert store.revoke(record.token_id) is False
    assert store.revoke("nope") is False


def test_listing_shows_state_but_nothing_secret(store: TokenStore) -> None:
    token, first = store.create("alice", ODOO_KEY, frozenset({READ}))
    _, second = store.create("bob", "bobs-key", frozenset({READ, DRAFT}))
    store.revoke(first.token_id)

    records = store.list()

    assert [r.token_id for r in records] == [first.token_id, second.token_id]
    assert records[0].revoked_at is not None
    assert records[1].revoked_at is None
    assert token not in repr(records)
    assert ODOO_KEY not in repr(records)
    assert "bobs-key" not in repr(records)


def test_scopes_must_be_known(store: TokenStore) -> None:
    with pytest.raises(ValueError, match="scope"):
        store.create("alice", ODOO_KEY, frozenset({"odoo:everything"}))


def test_user_and_key_must_not_be_empty(store: TokenStore) -> None:
    with pytest.raises(ValueError, match="user"):
        store.create("  ", ODOO_KEY, frozenset({READ}))
    with pytest.raises(ValueError, match="Odoo API key"):
        store.create("alice", "", frozenset({READ}))


def test_data_survives_reopening_the_store(tmp_path: Path, box: SecretBox) -> None:
    token, _ = TokenStore(tmp_path / "tokens.db", box).create("alice", ODOO_KEY, frozenset({READ}))

    grant = TokenStore(tmp_path / "tokens.db", box).lookup(token)

    assert grant is not None
    assert grant.odoo_api_key == ODOO_KEY


@pytest.mark.skipif(not hasattr(__import__("os"), "geteuid"), reason="POSIX permissions only")
def test_the_database_file_is_private_to_the_owner(store: TokenStore, tmp_path: Path) -> None:
    store.create("alice", ODOO_KEY, frozenset({READ}))

    assert (tmp_path / "tokens.db").stat().st_mode & 0o077 == 0
