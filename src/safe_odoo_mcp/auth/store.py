"""SQLite store of MCP tokens: SHA-256 of each token, and its user's Odoo API key encrypted."""

import contextlib
import hashlib
import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from safe_odoo_mcp.auth.crypto import SecretBox

READ = "odoo:read"
DRAFT = "odoo:draft"
KNOWN_SCOPES = frozenset({READ, DRAFT})
TOKEN_PREFIX = "somcp_"  # noqa: S105 - a public prefix, not a secret
TOKEN_BYTES = 32  # 256 bits
TOKEN_ID_BYTES = 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    token_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    user TEXT NOT NULL,
    scopes TEXT NOT NULL,
    odoo_api_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
)
"""


@dataclass(frozen=True, slots=True)
class TokenRecord:
    """Everything about a token that is safe to show: never the token or the Odoo key."""

    token_id: str
    user: str
    scopes: frozenset[str]
    created_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class Grant:
    record: TokenRecord
    odoo_api_key: str = ""

    def __repr__(self) -> str:
        return f"Grant({self.record!r})"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _record(row: sqlite3.Row) -> TokenRecord:
    revoked = row["revoked_at"]
    return TokenRecord(
        token_id=row["token_id"],
        user=row["user"],
        scopes=frozenset(row["scopes"].split()),
        created_at=datetime.fromisoformat(row["created_at"]),
        revoked_at=datetime.fromisoformat(revoked) if revoked else None,
    )


class TokenStore:
    def __init__(self, path: Path, box: SecretBox) -> None:
        self._path = path
        self._box = box
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(_SCHEMA)
        # Best effort: on Windows chmod only toggles the read-only flag.
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def create(
        self, user: str, odoo_api_key: str, scopes: frozenset[str]
    ) -> tuple[str, TokenRecord]:
        """Returns the token, which is not recoverable afterwards, and its record."""
        user = user.strip()
        if not user:
            raise ValueError("The user must not be empty")
        if not odoo_api_key:
            raise ValueError("The Odoo API key must not be empty")
        unknown = scopes - KNOWN_SCOPES
        if unknown or not scopes:
            raise ValueError(f"Unknown or missing scope: {sorted(unknown) or 'none given'}")
        token = TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)
        token_id = secrets.token_hex(TOKEN_ID_BYTES)
        with self._connect() as db:
            db.execute(
                "INSERT INTO tokens VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (
                    token_id,
                    _hash(token),
                    user,
                    " ".join(sorted(scopes)),
                    self._box.encrypt(odoo_api_key),
                    _now(),
                ),
            )
            row = db.execute("SELECT * FROM tokens WHERE token_id = ?", (token_id,)).fetchone()
        return token, _record(row)

    def lookup(self, token: str) -> Grant | None:
        """The grant of a live token; ``None`` if unknown, malformed or revoked."""
        if not token.startswith(TOKEN_PREFIX):
            return None
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM tokens WHERE token_hash = ? AND revoked_at IS NULL", (_hash(token),)
            ).fetchone()
        if row is None:
            return None
        return Grant(_record(row), self._box.decrypt(row["odoo_api_key"]))

    def revoke(self, token_id: str) -> bool:
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE tokens SET revoked_at = ? WHERE token_id = ? AND revoked_at IS NULL",
                (_now(), token_id),
            )
            return cursor.rowcount == 1

    def list(self) -> list[TokenRecord]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM tokens ORDER BY created_at, rowid").fetchall()
        return [_record(row) for row in rows]
