"""One JSON line per tool call, on stderr. Never the content of the arguments."""

import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

logger = logging.getLogger("safe_odoo_mcp.audit")

Outcome = Literal["ok", "error", "rejected"]


class AuditRecord:
    def __init__(self, tool: str, user: str | None = None, token_id: str | None = None) -> None:
        self.tool = tool
        self.user = user
        self.token_id = token_id
        self.outcome: Outcome = "error"
        self.rows: int | None = None
        # Length of the free-text arguments, never their content.
        self.arg_chars: int | None = None

    def ok(self, rows: int) -> None:
        self.outcome = "ok"
        self.rows = rows

    def rejected(self) -> None:
        self.outcome = "rejected"


@contextmanager
def audited(
    tool: str, user: str | None = None, token_id: str | None = None
) -> Iterator[AuditRecord]:
    record = AuditRecord(tool, user, token_id)
    started = time.monotonic()
    try:
        yield record
    finally:
        logger.info(
            json.dumps(
                {
                    "tool": record.tool,
                    "user": record.user,
                    "token_id": record.token_id,
                    "outcome": record.outcome,
                    "rows": record.rows,
                    "arg_chars": record.arg_chars,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                }
            )
        )
